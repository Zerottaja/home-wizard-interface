# Home Wizard Interface

A small Python application that connects to the local WebSocket API (v2) of a
HomeWizard energy meter (for example the P1 HAN meter), subscribes to live
measurements, and stores them in SQLite.

The project contains two independent scripts:

| Script | Purpose |
| --- | --- |
| `home-wizard-interface.py` | Long-running logger. Connects, authenticates, subscribes to `measurement`, and writes every update to SQLite. Reconnects automatically if the connection drops. |
| `cleanup-measurements.py` | One-shot retention script. Deletes rows whose `received_at` timestamp is older than a given number of days. Suitable for cron. |

## Requirements

- Linux or another Unix-like system
- Python 3.11 or newer
- A HomeWizard device with API v2 support (check the vendor documentation)
- Network access to the HomeWizard device
- The device API token and the manufacturer-provided CA certificate
- systemd, if you want to install it as a service (for example Raspberry Pi OS)

## Installation

```bash
git clone https://github.com/Zerottaja/home-wizard-interface.git
cd home-wizard-interface

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp config.ini.example config.ini
chmod 600 config.ini
```

Edit `config.ini` and fill in at least `host`, `cert_name`, `ca_file`, and
`token`. See [Configuration](#configuration) below.

### API token

The P1 meter only issues a token while it is in pairing mode:

1. Press the button on the device.
2. Request a token within the pairing window:

   ```bash
   curl -k https://<host>/api/user \
     -H "X-Api-Version: 2" \
     -H "Content-Type: application/json" \
     -d '{"name": "local/home-wizard-interface"}'
   ```

3. Put the returned token in `config.ini` as `token`.

The `-k` is needed because the device certificate is not valid for the IP
address. The token grants full access to the device, so treat `config.ini` as a
secret.

### Certificate

Point `ca_file` at the PEM file supplied by HomeWizard. There is no need to
install it in the system trust store; the scripts load it directly. HomeWizard
certificates are not valid for the device IP, so `cert_name` must contain the
DNS name from the certificate's Subject Alternative Name. You can inspect it
with:

```bash
openssl s_client -connect <host>:443 -showcerts </dev/null 2>/dev/null \
  | openssl x509 -noout -ext subjectAltName
```

The HomeWizard CA is an old X.509 v1 certificate and its leaf certificates lack
Authority Key Identifier/Subject Key Identifier extensions. Python 3.13 and
newer enable OpenSSL's `VERIFY_X509_STRICT` mode by default, which rejects such
certificates with `Missing Authority Key Identifier`. The logger clears only
that strict flag: the chain is still verified against the configured CA and the
hostname is still checked against `cert_name`.

## Configuration

`config.ini` is read from the same directory as the scripts, so both can be
started from any working directory.

```ini
[device]
host = 192.168.1.149
port = 443
cert_name = <serial>.p1dongle.device.homewizard.energy
ca_file = /path/to/homewizard-ca.pem
token = <TOKEN>

[connection]
path = /api/ws
topic = measurement
reconnect_delay = 5

[database]
directory = measurement-db
filename = measurements.sqlite3
```

| Section | Key | Description |
| --- | --- | --- |
| `device` | `host` | IP address or hostname of the device |
| `device` | `port` | HTTPS/WSS port, normally `443` |
| `device` | `cert_name` | DNS name from the certificate SAN, used for hostname verification |
| `device` | `ca_file` | Path to the HomeWizard CA certificate |
| `device` | `token` | API token |
| `connection` | `path` | WebSocket endpoint path, normally `/api/ws` |
| `connection` | `topic` | Topic to subscribe to, normally `measurement` |
| `connection` | `reconnect_delay` | Seconds to wait before reconnecting |
| `database` | `directory` | Database directory, relative to the scripts or absolute |
| `database` | `filename` | SQLite database file name |

## Running the logger

```bash
.venv/bin/python home-wizard-interface.py
```

Output looks like:

```text
database: /home/user/home-wizard-interface/measurement-db/measurements.sqlite3
<<< {'type': 'authorization_requested', 'data': {'api_version': '2.3.0'}}
>>> authorization
<<< {'type': 'authorized'}
>>> subscribe measurement
<<< {'type': 'measurement', 'data': {'power_w': 1750, ...}}
```

Stop it with `Ctrl+C`. The database file and its directory are created on first
start. The `measurement` table stores the documented API v2 measurement fields
as columns, plus the complete original JSON in `raw`. Rows are deduplicated on
`(unique_id, timestamp)` and an index exists on `received_at` for cleanup.

The database uses WAL mode, so `measurements.sqlite3-wal` and
`measurements.sqlite3-shm` may exist while the logger is running. They are
checkpointed on a clean shutdown.

Example query:

```bash
sqlite3 measurement-db/measurements.sqlite3 \
  "SELECT timestamp, power_w, voltage_l1_v FROM measurement ORDER BY id DESC LIMIT 10;"
```

## Installing as a systemd service

On Raspberry Pi OS (or another systemd-based distribution), the included
`install-service.sh` script installs the logger as a system service that starts
at boot:

```bash
sudo ./install-service.sh
```

The service runs as the user that invoked `sudo`. Use `--user USER` to run it as
a different user, or `--dry-run` to print the generated unit file without
installing anything. The script checks that the virtual environment and
`config.ini` exist and that the service user can read the configuration.

The generated unit discards the logger's stdout, which contains one line per
measurement, and keeps stderr in the systemd journal. It starts after
`network-online.target`, restarts the process if it fails, and is enabled at
boot.

```bash
systemctl status home-wizard-interface
journalctl -u home-wizard-interface -f
```

Uninstall with:

```bash
sudo systemctl disable --now home-wizard-interface
sudo rm /etc/systemd/system/home-wizard-interface.service
```

## Storage growth

With continuous logging, the database grows by roughly **23 MB per day** for
the P1 meter data used during development:

| Measurement | Value |
| --- | --- |
| Median interval between measurements | 2.999 s |
| Rows per day | 28,800 |
| Storage per row (table + indexes) | ~790 bytes |
| Estimated growth | ~22.8 MB/day (21.7 MiB/day) |
| Estimated growth per week | ~160 MB |
| Estimated growth per year | ~8.3 GB |
| 90-day retention steady state | ~2.0 GB |

The per-row cost consists of approximately 684 bytes for the `measurement`
table and 106 bytes for its three indexes (`measurement_received_at_idx`,
`measurement_timestamp_idx`, and the unique `(unique_id, timestamp)` index).

These figures were measured as follows:

1. The interval is the median difference between consecutive `received_at`
   values in a continuous logging run. The arithmetic mean over the whole
   table is not representative because gaps between separate runs (device
   offline, script restarted) heavily skew it.
2. The row size was measured by copying the database, inserting 100,000 rows
   with the same field shape, running `VACUUM`, and comparing SQLite `dbstat`
   page sizes before and after. Indexes are included in the result.

The general formula is:

```text
rows per day = 86,400 / interval_seconds
growth per day = rows per day * bytes_per_row
```

Actual growth depends on which optional API fields the smart meter provides.
Rows with extra fields, such as externally connected gas or water meters in the
`raw` JSON, are larger. The `raw` column is the largest single contributor per
row. WAL files add temporary overhead while the logger is running but are
checkpointed on a clean shutdown.

## Cleaning up old measurements

`cleanup-measurements.py` takes the retention period in days as a positional
argument:

```bash
./cleanup-measurements.py 90
```

It deletes rows where `received_at` is older than `now - 90 days`, in batches,
and prints the database path, cutoff timestamp, and number of deleted rows. It
never creates or migrates the database; if the database or table does not
exist, it exits successfully with a message.

Weekly cron example (absolute paths are recommended because cron uses a
different working directory):

```cron
0 3 * * 0 /home/user/home-wizard-interface/.venv/bin/python /home/user/home-wizard-interface/cleanup-measurements.py 90
```

The cleanup script only uses the Python standard library, so the system Python
is sufficient.

## Project layout

```text
home-wizard-interface.py   Logger
cleanup-measurements.py    Retention cleanup
install-service.sh         systemd service installer
config.ini.example         Configuration template
requirements.txt           Python dependencies
README.md                  This file
```

`config.ini` and the database directory are excluded from git.
