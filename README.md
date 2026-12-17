# oci-capacity-catcher

Retry an Oracle Cloud instance launch until capacity appears, then record
`SUCCESS.json` and exit. Built for unattended, multi-account operation:
one process (or container) per account/target, credentials and target
configuration supplied by the deployer, sentinel files as the contract
with whatever supervises it.

Inspired by [alexpua/oci-arm-catcher](https://github.com/alexpua/oci-arm-catcher)
(MIT). This is an independent implementation on the official OCI Python
SDK; no code is shared.

## What you need before starting

Prepare these five things; everything else is discovered for you.

1. **An Oracle Cloud account** whose home region is where you want the
   instance. Always Free capacity only exists in the home region, and
   free limits apply per account — check your current allowance in the
   console before choosing `--ocpus` / `--memory-gbs`.
2. **A public subnet** in that region. If you have never created
   networking, use the console's *Networking → Virtual cloud networks →
   Start VCN Wizard → Create VCN with Internet Connectivity*; it makes
   the VCN, public subnet and gateway in one pass. `discover.py` finds
   the subnet for you, but it cannot create one.
3. **OCI API credentials**: the `oci_config` file plus its `.pem`
   private key (step 1 of Quick start below).
4. **An SSH key pair** for logging into the instance once it exists.
   No key yet: `ssh-keygen -t ed25519` creates one; you pass the
   `.pub` file to `discover.py` and keep the private half yourself.
5. **Python 3.11+** (or Docker) on a machine that can stay on. The
   catcher may retry for hours or days; run it somewhere always-on.

Files you end up with, side by side: `catcher.py`, `discover.py`,
`oci_config`, your `.pem`, and the generated `arm_catcher.json`.
The middle three are credentials/configuration — keep them private;
they are gitignored if you work inside a clone.

## Quick start

1. **Get OCI API credentials** (one time, in the Oracle Cloud console):
   profile menu → *My profile* → *API keys* → *Add API key* →
   *Generate API key pair* → download the private key (`.pem`), then
   *Add*. The console then shows a configuration file preview; save it
   as `oci_config` next to `catcher.py` and set its `key_file` line to
   the downloaded `.pem` path. Keep both files private; they are your
   account credentials and are gitignored here.
   (With the OCI CLI installed, `oci setup config` does the same.)
2. **Generate the catcher config** (read-only; lists availability
   domains, subnets and images, creates nothing):

   ```sh
   pip install -r requirements.txt
   python3 discover.py --check   # validate credentials, write nothing
   python3 discover.py           # write arm_catcher.json
   ```

   No arguments needed in the common case: credentials are found in
   `./oci_config` or `~/.oci/config` (a dead `key_file` path is repaired
   automatically when exactly one `.pem` sits beside the config), the
   SSH public key in `~/.ssh/id_ed25519.pub` / `id_rsa.pub`, and the
   instance name defaults to `capacity-catcher-1`. Pass
   `--instance-name`, `--ssh-key-file`, `--shape`, `--ocpus` or
   `--memory-gbs` to override. With several public subnets it asks
   which one in a terminal, else picks the first and says so.
3. **Run it**: `python3 catcher.py` (or the Docker command below).
   It retries until capacity appears, then writes `SUCCESS.json`.

## Behavior

- If `SUCCESS.json` already exists, exit immediately.
- On startup, sleep a random 0..`interval_seconds` before the first
  attempt, so several catchers restarted together do not hit the API
  in lockstep (disable with `"startup_jitter": false` in the config or
  `CATCHER_STARTUP_JITTER=0` in the environment).
- If an instance with the configured name already exists and is running
  or provisioning, record it in `SUCCESS.json` and exit. That check
  runs on the first attempt, every 20 attempts after that, and after
  any launch whose outcome was ambiguous (timeout/connection error);
  a definite capacity/429 rejection cannot have created an instance,
  so skipping the check then halves API calls and 429 exposure. If an
  ambiguous launch cannot be verified, the catcher waits and re-checks
  instead of launching again, so it never creates a duplicate.
- Otherwise attempt `LaunchInstance`, rotating availability domains.
- Capacity / transient server errors: retry after `interval_seconds`
  with ±30% jitter.
- Rate limiting (429): progressive backoff — first 429 waits
  1.5× the interval, consecutive ones double it, capped at 900s
  (±30% jitter throughout). A capacity response resets the streak,
  so an isolated 429 stays cheap.
- Any other error: write `FATAL.txt` and exit 2, so a human looks at it.

## Configuration

JSON file at `$CATCHER_CONFIG` (default `arm_catcher.json` beside
`catcher.py`). All values are the deployer's own; missing required keys
abort startup with the list of what is missing.

Required: `instance_name`, `shape`, `image_id`, `subnet_id`,
`ssh_authorized_keys`, `ads` (availability-domain list), `region`,
`account` (label recorded in `SUCCESS.json`).

Optional: `ocpus` and `memory_gbs` (flex shapes only — a
`shape_config` is sent only when at least one of them is present, the
other defaulting to 2 OCPUs / 12 GB; omit both for fixed shapes such
as `VM.Standard.E2.1.Micro`, which OCI rejects if a `shape_config` is
sent — `discover.py --shape VM.Standard.E2.1.Micro` omits them for
you), `boot_volume_gbs` (150),
`interval_seconds` (180), `startup_jitter` (true; random startup
delay, see Behavior), `oci_config` (path to the OCI SDK config file,
default `oci_config` beside the script). The OCI API key referenced by
that config stays with the deployer and is never part of this project.

## Run

```sh
python3 catcher.py
# or
docker build -t oci-capacity-catcher .
docker run -v "$PWD:/app" oci-capacity-catcher
```


## If it stops with FATAL.txt

`FATAL.txt` holds the OCI error that is not worth retrying. Common ones:

- `NotAuthorizedOrNotFound` — credentials or OCIDs wrong; re-check
  `oci_config` / `.pem`, then re-run `discover.py --force`.
- `LimitExceeded` — the requested shape/size exceeds your account
  limits; lower `--ocpus` / `--memory-gbs` or check free allowance.
- Image or subnet errors after a region change — OCIDs are regional;
  re-run `discover.py --force` in the new region.

Delete `FATAL.txt` before restarting; delete `SUCCESS.json` only if you
want to catch another instance under a new name.

## License

MIT. See [LICENSE](LICENSE).
