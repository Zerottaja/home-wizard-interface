import configparser
import json
import sqlite3
import ssl
import time
from pathlib import Path

from websockets.sync.client import connect

CONFIG_PATH = Path(__file__).with_name("config.ini")
HANDSHAKE_TIMEOUT = 15

# Field name -> SQLite type. Taken from the API v2 measurement endpoints; not
# every field is present for every device or smart meter, so all are nullable.
TEXT_COLUMNS = [
    "unique_id",
    "meter_model",
    "timestamp",
    "monthly_power_peak_timestamp",
]

REAL_COLUMNS = [
    "protocol_version",
    "tariff",
    "energy_import_kwh",
    "energy_import_t1_kwh",
    "energy_import_t2_kwh",
    "energy_import_t3_kwh",
    "energy_import_t4_kwh",
    "energy_export_kwh",
    "energy_export_t1_kwh",
    "energy_export_t2_kwh",
    "energy_export_t3_kwh",
    "energy_export_t4_kwh",
    "power_w",
    "power_l1_w",
    "power_l2_w",
    "power_l3_w",
    "voltage_v",
    "voltage_l1_v",
    "voltage_l2_v",
    "voltage_l3_v",
    "current_a",
    "current_l1_a",
    "current_l2_a",
    "current_l3_a",
    "frequency_hz",
    "apparent_current_a",
    "apparent_current_l1_a",
    "apparent_current_l2_a",
    "apparent_current_l3_a",
    "reactive_current_a",
    "reactive_current_l1_a",
    "reactive_current_l2_a",
    "reactive_current_l3_a",
    "apparent_power_va",
    "apparent_power_l1_va",
    "apparent_power_l2_va",
    "apparent_power_l3_va",
    "reactive_power_var",
    "reactive_power_l1_var",
    "reactive_power_l2_var",
    "reactive_power_l3_var",
    "power_factor",
    "power_factor_l1",
    "power_factor_l2",
    "power_factor_l3",
    "voltage_sag_l1_count",
    "voltage_sag_l2_count",
    "voltage_sag_l3_count",
    "voltage_swell_l1_count",
    "voltage_swell_l2_count",
    "voltage_swell_l3_count",
    "any_power_fail_count",
    "long_power_fail_count",
    "average_power_15m_w",
    "monthly_power_peak_w",
    "state_of_charge_pct",
    "cycles",
]

MEASUREMENT_COLUMNS = {
    **{name: "TEXT" for name in TEXT_COLUMNS},
    **{name: "REAL" for name in REAL_COLUMNS},
}

COLUMNS_SQL = ",\n    ".join(f"{name} {kind}" for name, kind in MEASUREMENT_COLUMNS.items())

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS measurement (
    id INTEGER PRIMARY KEY,
    received_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    {COLUMNS_SQL},
    raw TEXT NOT NULL,
    UNIQUE (unique_id, timestamp)
);
CREATE INDEX IF NOT EXISTS measurement_timestamp_idx ON measurement (timestamp);
CREATE INDEX IF NOT EXISTS measurement_received_at_idx ON measurement (received_at);
"""

INSERT_SQL = (
    "INSERT OR IGNORE INTO measurement ("
    + ", ".join(MEASUREMENT_COLUMNS)
    + ", raw) VALUES ("
    + ", ".join(f":{name}" for name in MEASUREMENT_COLUMNS)
    + ", :raw)"
)


class AuthorizationError(Exception):
    pass


def load_config():
    config = configparser.ConfigParser(interpolation=None)
    if not config.read(CONFIG_PATH):
        raise SystemExit(f"config file not found: {CONFIG_PATH}")

    device = config["device"]
    connection = config["connection"]
    database = config["database"]

    db_dir = Path(database["directory"]).expanduser()
    db_path = CONFIG_PATH.parent / db_dir / database["filename"]

    return {
        "uri": f"wss://{device['host']}:{device['port']}{connection['path']}",
        "cert_name": device["cert_name"],
        "ca_file": device["ca_file"],
        "token": device["token"],
        "topic": connection["topic"],
        "reconnect_delay": connection.getfloat("reconnect_delay", fallback=5),
        "db_path": db_path,
    }


def init_db(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def store_measurement(conn, data):
    row = {name: data.get(name) for name in MEASUREMENT_COLUMNS}
    row["raw"] = json.dumps(data, separators=(",", ":"))
    conn.execute(INSERT_SQL, row)
    conn.commit()


def send(websocket, message_type, data=None):
    payload = {"type": message_type}
    if data is not None:
        payload["data"] = data
    websocket.send(json.dumps(payload))


def recv_json(websocket, timeout=None):
    message = json.loads(websocket.recv(timeout=timeout))
    print(f"<<< {message}")
    return message


def stream(cfg, conn):
    ctx = ssl.create_default_context(cafile=cfg["ca_file"])
    # HomeWizard's CA is an X.509 v1 cert and the leaf has no AKID/SKID, which
    # OpenSSL's strict mode (enabled by default in Python 3.13+) rejects.
    ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT

    # The certificate isn't valid for the IP; verify it against its SAN instead.
    with connect(cfg["uri"], ssl=ctx, server_hostname=cfg["cert_name"]) as websocket:
        # The device starts by requesting authorization. Don't send anything else
        # before completing this handshake.
        recv_json(websocket, timeout=HANDSHAKE_TIMEOUT)

        send(websocket, "authorization", cfg["token"])
        print(">>> authorization")

        reply = recv_json(websocket, timeout=HANDSHAKE_TIMEOUT)
        if reply.get("type") == "error":
            raise AuthorizationError(reply["data"]["message"])
        if reply.get("type") != "authorized":
            raise AuthorizationError(f"unexpected reply: {reply}")

        send(websocket, "subscribe", cfg["topic"])
        print(f">>> subscribe {cfg['topic']}")

        while True:
            reply = recv_json(websocket)
            if reply.get("type") == "error":
                print(f"device error: {reply['data']['message']}")
            elif reply.get("type") == "measurement" and isinstance(reply.get("data"), dict):
                try:
                    store_measurement(conn, reply["data"])
                except sqlite3.Error as exc:
                    print(f"database error: {exc}")


def main():
    cfg = load_config()
    conn = init_db(cfg["db_path"])
    print(f"database: {cfg['db_path']}")

    try:
        while True:
            try:
                stream(cfg, conn)
            except KeyboardInterrupt:
                return
            except BrokenPipeError:
                return
            except AuthorizationError as exc:
                print(f"authorization failed: {exc}")
                return
            except Exception as exc:
                print(f"connection lost: {exc}; reconnecting in {cfg['reconnect_delay']:g}s")
                time.sleep(cfg["reconnect_delay"])
    finally:
        conn.close()


if __name__ == "__main__":
    main()
