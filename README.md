# oci-capacity-catcher

Retry an Oracle Cloud instance launch until capacity appears, then record
`SUCCESS.json` and exit. Built for unattended, multi-account operation:
one process (or container) per account/target, credentials and target
configuration supplied by the deployer, sentinel files as the contract
with whatever supervises it.

Inspired by [alexpua/oci-arm-catcher](https://github.com/alexpua/oci-arm-catcher)
(MIT). This is an independent implementation on the official OCI Python
SDK; no code is shared.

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
   python3 discover.py --instance-name my-instance \
       --ssh-key-file ~/.ssh/id_ed25519.pub
   ```

   This writes `arm_catcher.json` with the discovered OCIDs. Review it;
   if several subnets exist it picks the first public one and says so.
3. **Run it**: `python3 catcher.py` (or the Docker command below).
   It retries until capacity appears, then writes `SUCCESS.json`.

## Behavior

- If `SUCCESS.json` already exists, exit immediately.
- If an instance with the configured name already exists and is running
  or provisioning, record it in `SUCCESS.json` and exit.
- Otherwise attempt `LaunchInstance`, rotating availability domains.
- Capacity / transient server errors: retry after `interval_seconds`.
- Rate limiting (429): retry after twice the interval.
- Any other error: write `FATAL.txt` and exit 2, so a human looks at it.

## Configuration

JSON file at `$CATCHER_CONFIG` (default `arm_catcher.json` beside
`catcher.py`). All values are the deployer's own; missing required keys
abort startup with the list of what is missing.

Required: `instance_name`, `shape`, `image_id`, `subnet_id`,
`ssh_authorized_keys`, `ads` (availability-domain list), `region`,
`account` (label recorded in `SUCCESS.json`).

Optional: `ocpus` (2), `memory_gbs` (12), `boot_volume_gbs` (150),
`interval_seconds` (180), `oci_config` (path to the OCI SDK config file,
default `oci_config` beside the script). The OCI API key referenced by
that config stays with the deployer and is never part of this project.

## Run

```sh
python3 catcher.py
# or
docker build -t oci-capacity-catcher .
docker run -v "$PWD:/app" oci-capacity-catcher
```

## License

MIT. See [LICENSE](LICENSE).
