#!/usr/bin/env python3
"""Read-only helper: discover the OCIDs catcher.py needs and write its config.

Uses the deployer's own OCI credentials (SDK config file). It only lists
availability domains, subnets and images; it never creates anything.

Usage:
  python3 discover.py --instance-name <name> --ssh-key-file <pubkey>
                      [--oci-config <path>] [--shape <shape>]
                      [--output arm_catcher.json] [--force]
"""
import argparse, json, os, sys

import oci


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


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--instance-name", required=True)
    ap.add_argument("--ssh-key-file", required=True,
                    help="path to the SSH public key file to install")
    ap.add_argument("--oci-config", default="oci_config",
                    help="OCI SDK config file (default: oci_config)")
    ap.add_argument("--shape", default="VM.Standard.A1.Flex")
    ap.add_argument("--ocpus", type=float, default=2)
    ap.add_argument("--memory-gbs", type=float, default=12)
    ap.add_argument("--output", default="arm_catcher.json")
    ap.add_argument("--force", action="store_true",
                    help="overwrite the output file if it exists")
    args = ap.parse_args(argv)

    if os.path.exists(args.output) and not args.force:
        print(f"{args.output} already exists; pass --force to overwrite",
              file=sys.stderr)
        return 2
    with open(args.ssh_key_file, encoding="utf-8") as f:
        ssh_key = f.read().strip()
    if not ssh_key.startswith(("ssh-ed25519 ", "ssh-rsa ", "ssh-ecdsa ")):
        print("ssh key file does not contain a public key line", file=sys.stderr)
        return 2

    cfg = oci.config.from_file(args.oci_config, "DEFAULT")
    tenancy = cfg["tenancy"]
    identity = oci.identity.IdentityClient(cfg)
    network = oci.core.VirtualNetworkClient(cfg)
    compute = oci.core.ComputeClient(cfg)

    ads = [a.name for a in identity.list_availability_domains(tenancy).data]
    subnets = network.list_subnets(tenancy).data
    subnet = pick_subnet(subnets)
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

    config = {
        "instance_name": args.instance_name,
        "shape": args.shape,
        "ocpus": args.ocpus,
        "memory_gbs": args.memory_gbs,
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
    print(f"  availability domains: {', '.join(ads)}")
    print(f"  subnet: {subnet.display_name} ({subnet.id})")
    print(f"  image:  {image.display_name} ({image.id})")
    if len(subnets) > 1:
        print(f"  note: {len(subnets)} subnets exist; picked the first "
              "public one. Edit subnet_id if you want another.")
    print("Review the file, then run: python3 catcher.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
