#!/usr/bin/env python3
"""oci-capacity-catcher: retry an Oracle Cloud instance launch until
capacity appears, then record SUCCESS.json and exit.

Inspired by alexpua/oci-arm-catcher (MIT); this is an independent
implementation using the official OCI Python SDK, with a sentinel-file
contract for unattended multi-account operation:
  SUCCESS.json  written once the instance exists (launched or found)
  FATAL.txt     written on a non-retryable error; the process exits 2
Capacity and transient errors retry on a jittered interval; rate
limiting (429) backs off progressively; anything else is fatal so a
human looks at it. To stay under OCI rate limits the existing-instance
check runs only on the first attempt, every 20 attempts after that,
and after any launch whose outcome was ambiguous (timeout/connection
error) -- a definite capacity/429 rejection cannot have created an
instance, so re-checking then only burns API quota. Startup also
sleeps a random 0..interval first, so several catchers restarted
together do not hit the API in lockstep.

Configuration is a JSON file supplied by the deployer (path from
$CATCHER_CONFIG, default arm_catcher.json beside this script). Required
keys: instance_name, shape, image_id, subnet_id, ssh_authorized_keys,
ads (list of availability domains), region, account (a label recorded in
SUCCESS.json). Optional: ocpus and memory_gbs (flex shapes only; omit
both for fixed shapes such as VM.Standard.E2.1.Micro, which OCI rejects
if a shape_config is sent), boot_volume_gbs
(150), interval_seconds (180), startup_jitter (true; set false, or
env CATCHER_STARTUP_JITTER=0, to skip the random startup delay),
oci_config (path, default oci_config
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


def jittered(base, rand=random.uniform):
    """base seconds with +/-30% jitter, as whole seconds."""
    return max(1, round(base * rand(0.7, 1.3)))


def rate_limit_wait(interval, streak, rand=random.uniform):
    """Wait after the streak-th consecutive 429 (streak >= 1).

    First 429 waits interval*1.5, each consecutive one doubles it,
    capped at 900s; +/-30% jitter applies before the cap. A capacity
    response resets the streak, so isolated 429s stay cheap.
    """
    return min(900, jittered(interval * 1.5 * 2 ** (streak - 1), rand))


def should_check_existing(attempt, ambiguous):
    """Whether to list instances before this attempt's launch.

    First attempt, every 20 attempts after that, and whenever the
    previous launch outcome was ambiguous. Definite rejections
    (capacity/429) skip the check: no instance can exist from them.
    """
    return ambiguous or attempt == 1 or (attempt - 1) % 20 == 0


def startup_jitter_enabled(cfg, env=None):
    env = os.environ if env is None else env
    if env.get('CATCHER_STARTUP_JITTER', '').lower() in ('0', 'off', 'no', 'false'):
        return False
    return cfg.get('startup_jitter', True) is not False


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
if startup_jitter_enabled(C):
    delay = round(random.uniform(0, interval))
    if delay:
        log(f'startup jitter: first attempt in {delay}s'); time.sleep(delay)
attempt = 0
rate_limit_streak = 0
ambiguous = False  # previous launch may have created an instance
while True:
    attempt += 1
    if os.path.exists(SENTINEL):
        log('sentinel appeared, exit'); break
    check_failed = False
    try:
        ex = existing() if should_check_existing(attempt, ambiguous) else []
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
        check_failed = True
        log('existing check err', type(e).__name__, str(e)[:500])
    if not check_failed and should_check_existing(attempt, ambiguous):
        ambiguous = False  # verified: nothing ambiguous outstanding
    if check_failed and ambiguous:
        # Previous launch may have succeeded and we cannot verify;
        # launching again could create a duplicate. Wait and re-check.
        wait = jittered(interval)
        log(f'cannot verify ambiguous launch, retry check in {wait}s')
        time.sleep(wait); continue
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
            rate_limit_streak = 0; ambiguous = False
            wait = jittered(interval)
            log(f'capacity/no-host, retry in {wait}s'); time.sleep(wait); continue
        if kind == 'rate-limit':
            rate_limit_streak += 1; ambiguous = False
            wait = rate_limit_wait(interval, rate_limit_streak)
            log(f'rate limited, retry in {wait}s'); time.sleep(wait); continue
        with open(os.path.join(BASE, 'FATAL.txt'), 'w') as f:
            f.write(f'{e.status} {e.code} {e.message}\n')
        log('FATAL, stopping'); sys.exit(2)
    except Exception as e:
        # No definite response: the launch may have been accepted.
        ambiguous = True
        log('unexpected err', type(e).__name__, str(e)[:800])
        wait = jittered(interval); time.sleep(wait)
