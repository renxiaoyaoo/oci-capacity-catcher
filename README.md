# oci-capacity-catcher

Retry an Oracle Cloud instance launch until capacity appears, then record
`SUCCESS.json` and exit. Built for unattended, multi-account operation:
one process (or container) per account/target, credentials and target
configuration supplied by the deployer, sentinel files as the contract
with whatever supervises it.

Inspired by [alexpua/oci-arm-catcher](https://github.com/alexpua/oci-arm-catcher)
(MIT). This is an independent implementation on the official OCI Python
SDK; no code is shared.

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
pip install -r requirements.txt
python3 catcher.py
# or
docker build -t oci-capacity-catcher .
docker run -v "$PWD:/app" oci-capacity-catcher
```

## License

MIT. See [LICENSE](LICENSE).
