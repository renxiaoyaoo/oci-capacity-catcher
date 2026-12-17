#!/usr/bin/env python3
"""Read-only helper: discover the OCIDs catcher.py needs and write its config.

Uses the deployer's own OCI credentials (SDK config file). It only lists
availability domains, subnets and images; it never creates anything.

Usage:
  python3 discover.py [--instance-name <name>] [--ssh-key-file <pubkey>]
                      [--oci-config <path>] [--shape <shape>]
                      [--output arm_catcher.json] [--force] [--check]

Defaults keep the common case to one command: credentials are looked up
in ./oci_config then ~/.oci/config, the SSH public key in
~/.ssh/id_ed25519.pub then ~/.ssh/id_rsa.pub, and the instance name
defaults to capacity-catcher-1. --check only validates credentials and
reports region/subnet/image readiness without writing anything.
"""
import argparse, glob, json, os, sys

import oci

# Shapes with a fixed size: OCI rejects a shape_config for these, so
# the generated config omits ocpus/memory_gbs and catcher.py sends none.
FIXED_SHAPES = {"VM.Standard.E2.1.Micro"}


def size_fields(shape, ocpus, memory_gbs):
    """Config entries for shape sizing; empty for fixed shapes."""
    if shape in FIXED_SHAPES:
        return {}
    return {"ocpus": ocpus, "memory_gbs": memory_gbs}


def pick_subnet(subnets):
    """First subnet that allows public IPs, else None."""
    for s in subnets:
        if not getattr(s, "prohibit_public_ip_on_vnic", True):
            return s
    return None


def pick_image(images):
    """Newest image by creation time, else None."""
    if not images:
        return None
    return max(images, key=lambda i: getattr(i, "time_created", "") or "")


def find_oci_config(explicit=None):
    """Explicit path, else ./oci_config, else the standard ~/.oci/config."""
    if explicit:
        return explicit
    for cand in ("oci_config", os.path.expanduser("~/.oci/config")):
        if os.path.exists(cand):
            return cand
    return None


def find_ssh_key(explicit=None):
    if explicit:
        return explicit
    for cand in ("~/.ssh/id_ed25519.pub", "~/.ssh/id_rsa.pub"):
        path = os.path.expanduser(cand)
        if os.path.exists(path):
            return path
    return None


def fix_key_file(config_path):
    """If key_file in the OCI config points nowhere, look for a .pem beside
    the config (or in ~/.oci) and rewrite that one line. Returns the path
    used, or None if nothing needed fixing / nothing found."""
    try:
        with open(config_path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    for i, line in enumerate(lines):
        if line.strip().startswith("key_file"):
            current = os.path.expanduser(line.split("=", 1)[1].strip())
            if os.path.exists(current):
                return None
            search = [os.path.dirname(os.path.abspath(config_path)),
                      os.path.expanduser("~/.oci")]
            pems = [p for d in search for p in sorted(glob.glob(os.path.join(d, "*.pem")))]
            if len(pems) != 1:
                return None
            lines[i] = f"key_file={pems[0]}"
            with open(config_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            return pems[0]
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--instance-name", default="capacity-catcher-1")
    ap.add_argument("--ssh-key-file", default=None,
                    help="SSH public key file (default: ~/.ssh/id_ed25519.pub or id_rsa.pub)")
    ap.add_argument("--oci-config", default=None,
                    help="OCI SDK config file (default: ./oci_config or ~/.oci/config)")
    ap.add_argument("--check", action="store_true",
                    help="validate credentials and readiness, write nothing")
    ap.add_argument("--shape", default="VM.Standard.A1.Flex")
    ap.add_argument("--ocpus", type=float, default=2)
    ap.add_argument("--memory-gbs", type=float, default=12)
    ap.add_argument("--output", default="arm_catcher.json")
    ap.add_argument("--force", action="store_true",
                    help="overwrite the output file if it exists")
    args = ap.parse_args(argv)

    oci_config = find_oci_config(args.oci_config)
    if not oci_config:
        print("no OCI credentials found: put oci_config beside this script "
              "or run `oci setup config` (see README Quick start step 1)",
              file=sys.stderr)
        return 2
    fixed = fix_key_file(oci_config)
    if fixed:
        print(f"note: key_file in {oci_config} pointed nowhere; "
              f"rewrote it to {fixed}")
    ssh_key_file = find_ssh_key(args.ssh_key_file)
    if not ssh_key_file:
        print("no SSH public key found: create one with "
              "`ssh-keygen -t ed25519` or pass --ssh-key-file",
              file=sys.stderr)
        return 2
    if os.path.exists(args.output) and not args.force and not args.check:
        print(f"{args.output} already exists; pass --force to overwrite",
              file=sys.stderr)
        return 2
    with open(ssh_key_file, encoding="utf-8") as f:
        ssh_key = f.read().strip()
    if not ssh_key.startswith(("ssh-ed25519 ", "ssh-rsa ", "ssh-ecdsa ")):
        print("ssh key file does not contain a public key line", file=sys.stderr)
        return 2

    cfg = oci.config.from_file(oci_config, "DEFAULT")
    tenancy = cfg["tenancy"]
    identity = oci.identity.IdentityClient(cfg)
    network = oci.core.VirtualNetworkClient(cfg)
    compute = oci.core.ComputeClient(cfg)

    ads = [a.name for a in identity.list_availability_domains(tenancy).data]
    subnets = network.list_subnets(tenancy).data
    public = [s for s in subnets
              if not getattr(s, "prohibit_public_ip_on_vnic", True)]
    subnet = pick_subnet(subnets)
    if len(public) > 1 and sys.stdin.isatty() and not args.check:
        print("multiple public subnets:")
        for i, s in enumerate(public, 1):
            print(f"  {i}. {s.display_name} ({s.id})")
        choice = input(f"pick one [1-{len(public)}, default 1]: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(public):
            subnet = public[int(choice) - 1]
    if subnet is None:
        print("no subnet allowing public IPs found; create a public subnet "
              "in the OCI console first", file=sys.stderr)
        return 1
    images = compute.list_images(tenancy, shape=args.shape,
                                 sort_by="TIMECREATED",
                                 sort_order="DESC").data
    image = pick_image(images)
    if image is None:
        print(f"no image found for shape {args.shape}", file=sys.stderr)
        return 1

    if args.check:
        print(f"credentials ok; region={cfg.get('region', '')}")
        print(f"  availability domains: {', '.join(ads)}")
        print(f"  public subnet: {subnet.display_name}")
        print(f"  image for {args.shape}: {image.display_name}")
        print("ready: run `python3 discover.py` to write the config")
        return 0
    config = {
        "instance_name": args.instance_name,
        "shape": args.shape,
        **size_fields(args.shape, args.ocpus, args.memory_gbs),
        "image_id": image.id,
        "subnet_id": subnet.id,
        "ssh_authorized_keys": ssh_key,
        "ads": ads,
        "region": cfg.get("region", ""),
        "account": tenancy,
        "interval_seconds": 180,
    }
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)
        f.write("\n")
    print(f"wrote {args.output}")
    if args.shape in FIXED_SHAPES:
        print(f"  note: {args.shape} is a fixed shape; ocpus/memory_gbs "
              "omitted so no shape_config is sent.")
    print(f"  availability domains: {', '.join(ads)}")
    print(f"  subnet: {subnet.display_name} ({subnet.id})")
    print(f"  image:  {image.display_name} ({image.id})")
    if len(public) > 1 and not sys.stdin.isatty():
        print(f"  note: {len(public)} public subnets exist; picked the "
              "first. Edit subnet_id if you want another.")
    print("Review the file, then run: python3 catcher.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
