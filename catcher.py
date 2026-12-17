#!/usr/bin/env python3
"""oci-capacity-catcher: retry an Oracle Cloud instance launch until
capacity appears, then record SUCCESS.json and exit.

Inspired by alexpua/oci-arm-catcher (MIT); this is an independent
implementation using the official OCI Python SDK, with a sentinel-file
contract for unattended multi-account operation:
  SUCCESS.json  written once the instance exists (launched or found)
  FATAL.txt     written on a non-retryable error; the process exits 2
Capacity and transient errors retry on an interval; rate limiting backs
off harder; anything else is fatal so a human looks at it.

Configuration is a JSON file supplied by the deployer (path from
$CATCHER_CONFIG, default arm_catcher.json beside this script). Required
keys: instance_name, shape, image_id, subnet_id, ssh_authorized_keys,
ads (list of availability domains), region, account (a label recorded in
SUCCESS.json). Optional: ocpus and memory_gbs (flex shapes only; omit
both for fixed shapes such as VM.Standard.E2.1.Micro, which OCI rejects
if a shape_config is sent), boot_volume_gbs
(150), interval_seconds (180), oci_config (path, default oci_config
beside this script). OCI credentials stay in the deployer's oci_config
and key files; they are never part of this project.
"""
import oci, json, os, sys, time, random, datetime
BASE = os.path.dirname(os.path.abspath(__file__))
REQUIRED_KEYS = ('instance_name', 'shape', 'image_id', 'subnet_id',
                 'ssh_authorized_keys', 'ads', 'region', 'account')


def load_config(path=None):
    path = path or os.environ.get('CATCHER_CONFIG') or os.path.join(BASE, 'arm_catcher.json')
    with open(path) as f:
        cfg = json.load(f)
    missing = [k for k in REQUIRED_KEYS if not cfg.get(k)]
    if missing:
        raise SystemExit(f'catcher config {path} missing required keys: ' + ', '.join(missing))
    return cfg


def shape_size(cfg):
    """(ocpus, memory_gbs) for flex shapes, or None for fixed shapes.

    A shape_config is sent only when the config mentions ocpus or
    memory_gbs; with neither key the shape is treated as fixed-size
    (e.g. VM.Standard.E2.1.Micro) and no shape_config is sent, since
    OCI rejects one for fixed shapes. A lone key keeps the other's
    default (2 OCPUs / 12 GB).
    """
    if 'ocpus' not in cfg and 'memory_gbs' not in cfg:
        return None
    return float(cfg.get('ocpus', 2)), float(cfg.get('memory_gbs', 12))


def classify_error(status, code, message):
    """Return 'capacity', 'rate-limit' or 'fatal' for an OCI service error."""
    msg = (message or '') + ' ' + (code or '')
    if 'Out of host capacity' in msg or 'InternalError' in msg or (status or 0) >= 500:
        return 'capacity'
    if status == 429:
        return 'rate-limit'
    return 'fatal'


C = load_config()
SENTINEL = os.path.join(BASE, 'SUCCESS.json')
def log(*a):
    print(datetime.datetime.now(datetime.timezone.utc).isoformat(), *a, flush=True)
if os.path.exists(SENTINEL):
    log('sentinel exists, already succeeded, exiting'); sys.exit(0)
_oci_cfg = C.get('oci_config') or next(
    (p for p in (os.path.join(BASE, 'oci_config'),
                 os.path.expanduser('~/.oci/config')) if os.path.exists(p)),
    os.path.join(BASE, 'oci_config'))
cfg = oci.config.from_file(_oci_cfg, 'DEFAULT')
compute = oci.core.ComputeClient(cfg)
net = oci.core.VirtualNetworkClient(cfg)
comp = cfg['tenancy']
def existing():
    return [i for i in compute.list_instances(comp).data
            if i.lifecycle_state not in ('TERMINATED','TERMINATING')
            and i.display_name == C['instance_name']]
def get_ip(inst):
    try:
        atts = compute.list_vnic_attachments(comp, instance_id=inst.id).data
        if atts:
            vnic = net.get_vnic(atts[0].vnic_id).data
            return vnic.public_ip or vnic.private_ip
    except Exception as e:
        log('ip lookup err', e)
    return None
interval = C.get('interval_seconds', 180)
ads = C['ads']
attempt = 0
while True:
    attempt += 1
    if os.path.exists(SENTINEL):
        log('sentinel appeared, exit'); break
    try:
        ex = existing()
        if ex:
            i = ex[0]
            log(f"found existing {i.display_name} state={i.lifecycle_state}")
            if i.lifecycle_state in ('RUNNING','PROVISIONING','STARTING'):
                info = {'instance_id': i.id, 'display_name': i.display_name, 'shape': i.shape,
                        'region': C['region'], 'account': C['account'], 'public_ip': get_ip(i),
                        'found_existing': True,
                        'time_utc': datetime.datetime.now(datetime.timezone.utc).isoformat()}
                with open(SENTINEL, 'w') as f: json.dump(info, f, indent=2)
                log('SUCCESS (existing)', json.dumps(info)); break
    except Exception as e:
        log('existing check err', type(e).__name__, str(e)[:500])
    ad = ads[(attempt - 1) % len(ads)]
    size = shape_size(C)
    details = oci.core.models.LaunchInstanceDetails(
        availability_domain=ad,
        compartment_id=comp,
        display_name=C['instance_name'],
        shape=C['shape'],
        shape_config=(oci.core.models.LaunchInstanceShapeConfigDetails(
            ocpus=size[0], memory_in_gbs=size[1]) if size else None),
        source_details=oci.core.models.InstanceSourceViaImageDetails(
            image_id=C['image_id'], boot_volume_size_in_gbs=int(C.get('boot_volume_gbs', 150))),
        create_vnic_details=oci.core.models.CreateVnicDetails(
            subnet_id=C['subnet_id'], assign_public_ip=True,
            display_name=C['instance_name'] + '-vnic'),
        metadata={'ssh_authorized_keys': C['ssh_authorized_keys']},
        agent_config=oci.core.models.LaunchInstanceAgentConfigDetails(
            is_management_disabled=False, is_monitoring_disabled=False),
    )
    try:
        size_label = f"{size[0]:g}C/{size[1]:g}G" if size else "fixed shape"
        log(f"attempt {attempt}: launching {C['instance_name']} {C['shape']} {size_label} in {ad}")
        inst = compute.launch_instance(details).data
        log('launch accepted, instance id', inst.id, 'state', inst.lifecycle_state)
        ip = None
        for _ in range(30):
            time.sleep(10)
            try:
                cur = compute.get_instance(inst.id).data
                if cur.lifecycle_state == 'RUNNING':
                    ip = get_ip(cur); break
            except Exception as e:
                log('poll err', e)
        info = {'instance_id': inst.id, 'display_name': inst.display_name, 'shape': inst.shape,
                'region': C['region'], 'account': C['account'], 'public_ip': ip,
                'found_existing': False,
                'time_utc': datetime.datetime.now(datetime.timezone.utc).isoformat()}
        with open(SENTINEL, 'w') as f: json.dump(info, f, indent=2)
        log('SUCCESS', json.dumps(info)); break
    except oci.exceptions.ServiceError as e:
        msg = (e.message or '') + ' ' + (e.code or '')
        log(f"attempt {attempt} failed: status={e.status} code={e.code} message={e.message}")
        kind = classify_error(e.status, e.code, e.message)
        if kind == 'capacity':
            wait = interval + random.randint(0, 10)
            log(f'capacity/no-host, retry in {wait}s'); time.sleep(wait); continue
        if kind == 'rate-limit':
            wait = interval * 2 + random.randint(0, 60)
            log(f'rate limited, retry in {wait}s'); time.sleep(wait); continue
        with open(os.path.join(BASE, 'FATAL.txt'), 'w') as f:
            f.write(f'{e.status} {e.code} {e.message}\n')
        log('FATAL, stopping'); sys.exit(2)
    except Exception as e:
        log('unexpected err', type(e).__name__, str(e)[:800])
        wait = interval + random.randint(0, 20); time.sleep(wait)
