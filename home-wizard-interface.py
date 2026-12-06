import configparser
import json
import ssl
import time
from pathlib import Path

from websockets.sync.client import connect

CONFIG_PATH = Path(__file__).with_name("config.ini")
HANDSHAKE_TIMEOUT = 15


class AuthorizationError(Exception):
    pass


def load_config():
    config = configparser.ConfigParser(interpolation=None)
    if not config.read(CONFIG_PATH):
        raise SystemExit(f"config file not found: {CONFIG_PATH}")

    device = config["device"]
    connection = config["connection"]
    return {
        "uri": f"wss://{device['host']}:{device['port']}{connection['path']}",
        "cert_name": device["cert_name"],
        "ca_file": device["ca_file"],
        "token": device["token"],
        "topic": connection["topic"],
        "reconnect_delay": connection.getfloat("reconnect_delay", fallback=5),
    }


def send(websocket, message_type, data=None):
    payload = {"type": message_type}
    if data is not None:
        payload["data"] = data
    websocket.send(json.dumps(payload))


def recv_json(websocket, timeout=None):
    message = json.loads(websocket.recv(timeout=timeout))
    print(f"<<< {message}")
    return message


def stream(cfg):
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


def main():
    cfg = load_config()
    while True:
        try:
            stream(cfg)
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


if __name__ == "__main__":
    main()
