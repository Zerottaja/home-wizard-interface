#!/usr/bin/env bash
#
# Install home-wizard-interface.py as a systemd service that starts at boot.
# Intended for Raspberry Pi OS (or any systemd-based distribution).
#
set -euo pipefail

SERVICE_NAME="home-wizard-interface"
UNIT_PATH="/etc/systemd/system/${SERVICE_NAME}.service"

DRY_RUN=0
RUN_USER=""

usage() {
    cat <<EOF
Usage: sudo $0 [--user USER] [--dry-run]

Installs ${SERVICE_NAME}.service in /etc/systemd/system, enables it at boot,
and starts it.

Options:
  --user USER  Run the service as USER. Defaults to the user that invoked
               sudo, or the owner of config.ini when run directly as root.
  --dry-run    Print the generated unit file and exit without installing.
  -h, --help   Show this help.

The service discards stdout (each measurement is printed by the logger) and
leaves stderr in the systemd journal.
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --user)
            if [ $# -lt 2 ] || [ -z "$2" ]; then
                echo "error: --user requires a value" >&2
                exit 2
            fi
            RUN_USER="$2"
            shift 2
            ;;
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "error: unknown argument: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$PROJECT_DIR/.venv/bin/python"
MAIN="$PROJECT_DIR/home-wizard-interface.py"
CONFIG="$PROJECT_DIR/config.ini"

if [ ! -f "$MAIN" ]; then
    echo "error: $MAIN not found" >&2
    exit 1
fi

if [ ! -x "$PYTHON" ]; then
    echo "error: $PYTHON not found or not executable" >&2
    echo "Create the virtual environment and install requirements first:" >&2
    echo "  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
    exit 1
fi

if [ ! -f "$CONFIG" ]; then
    echo "error: $CONFIG not found" >&2
    echo "Copy config.ini.example to config.ini and fill it in first." >&2
    exit 1
fi

if [ -z "$RUN_USER" ]; then
    if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
        RUN_USER="$SUDO_USER"
    else
        RUN_USER="$(stat -c '%U' "$CONFIG")"
    fi
fi

if ! id -u "$RUN_USER" >/dev/null 2>&1; then
    echo "error: user '$RUN_USER' does not exist" >&2
    exit 1
fi

RUN_GROUP="$(id -gn "$RUN_USER")"

if [ "$DRY_RUN" -eq 0 ] && [ "$(id -u)" -ne 0 ]; then
    echo "error: this script must be run as root (try: sudo $0)" >&2
    exit 1
fi

UNIT_CONTENT="$(cat <<EOF
[Unit]
Description=HomeWizard measurement logger
Documentation=file://${PROJECT_DIR}/README.md
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=${RUN_USER}
Group=${RUN_GROUP}
WorkingDirectory=${PROJECT_DIR}
ExecStart=${PYTHON} ${MAIN}

# The logger prints every measurement to stdout. Discard it so the journal
# doesn't fill up; errors still go to the journal.
StandardOutput=null
StandardError=journal
SyslogIdentifier=${SERVICE_NAME}

# The logger reconnects on its own. Restart only if the process itself fails.
Restart=on-failure
RestartSec=10

# Let Python receive Ctrl+C-like SIGINT so it can close SQLite cleanly.
KillSignal=SIGINT
TimeoutStopSec=15

NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF
)"

if [ "$DRY_RUN" -eq 1 ]; then
    printf '%s\n' "$UNIT_CONTENT"
    exit 0
fi

if ! command -v systemctl >/dev/null 2>&1; then
    echo "error: systemctl not found; this script requires systemd" >&2
    exit 1
fi

# config.ini contains the API token and is usually mode 0600, so make sure the
# service user can actually read it.
if command -v runuser >/dev/null 2>&1; then
    if ! runuser -u "$RUN_USER" -- test -r "$CONFIG"; then
        echo "error: user '$RUN_USER' cannot read $CONFIG" >&2
        echo "Fix the file ownership/permissions or pass --user USER." >&2
        exit 1
    fi
fi

TMP_UNIT="$(mktemp)"
trap 'rm -f "$TMP_UNIT"' EXIT

printf '%s\n' "$UNIT_CONTENT" > "$TMP_UNIT"
install -m 0644 "$TMP_UNIT" "$UNIT_PATH"

systemctl daemon-reload
systemctl enable "${SERVICE_NAME}.service"
systemctl restart "${SERVICE_NAME}.service"

echo
echo "Installed ${UNIT_PATH}"
echo "Service user: ${RUN_USER}"
echo "Project dir:  ${PROJECT_DIR}"
echo
echo "View status:  systemctl status ${SERVICE_NAME}"
echo "View errors:  journalctl -u ${SERVICE_NAME} -f"
echo "Uninstall:    sudo systemctl disable --now ${SERVICE_NAME} && sudo rm ${UNIT_PATH}"
echo
systemctl --no-pager --full status "${SERVICE_NAME}.service" || true
