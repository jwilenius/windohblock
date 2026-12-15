#!/usr/bin/env bash
# Starts windohblock on this server, installs windohblock.service so it starts at boot, and checks that Blocky answers
# DNS lookups.
#
# Usage: ./start-server.sh [--ui-password PASSWORD] [--port PORT] [LISTEN_IP]
#
# PASSWORD protects the web UI, and the script saves it in .env.
# The first run needs it, and later runs reuse the password in .env.
# PORT is the web UI's port, 8880 unless .env saved another one, and the script saves it in .env.
# LISTEN_IP is the LAN address that Blocky listens on, and the script saves it in .env.
# Without it, the script reuses the address in .env, or detects the address of the default route when .env is missing.
# The script prints the address it chose, writes it to server-address.txt for the Windows setup, and finds the
# router address on the default route and sets it as the upstream in config/blocky.yml.
set -euo pipefail

readonly ENV_FILE=".env"
readonly ADDRESS_FILE="server-address.txt"
readonly BLOCKY_CONFIG="config/blocky.yml"
readonly CHECK_NAME="github.com"
readonly ANSWER_ATTEMPTS=15
readonly SERVICE_NAME="windohblock.service"
readonly SERVICE_PATH="/etc/systemd/system/$SERVICE_NAME"
readonly DEFAULT_UI_PORT=8880
readonly MAX_PORT=65535
readonly USAGE="Usage: $0 [--ui-password PASSWORD] [--port PORT] [LISTEN_IP]"

cd "$(dirname "$0")"

detect_lan_ip() {
    ip -4 route get 1.1.1.1 2>/dev/null | awk '{ for (i = 1; i < NF; i++) if ($i == "src") { print $(i + 1); exit } }'
}

detect_gateway() {
    ip -4 route get 1.1.1.1 2>/dev/null | awk '{ for (i = 1; i < NF; i++) if ($i == "via") { print $(i + 1); exit } }'
}

# Sets ARG_LISTEN_IP, ARG_UI_PASSWORD and ARG_UI_PORT, which stay empty when the command line leaves them out.
parse_arguments() {
    ARG_LISTEN_IP=""
    ARG_UI_PASSWORD=""
    ARG_UI_PORT=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --ui-password)
                [[ $# -ge 2 && -n $2 ]] || fail_usage "--ui-password needs a password."
                ARG_UI_PASSWORD="$2"
                shift 2
                ;;
            --ui-password=*)
                ARG_UI_PASSWORD="${1#--ui-password=}"
                [[ -n $ARG_UI_PASSWORD ]] || fail_usage "--ui-password needs a password."
                shift
                ;;
            --port)
                [[ $# -ge 2 && -n $2 ]] || fail_usage "--port needs a port number."
                ARG_UI_PORT="$2"
                shift 2
                ;;
            --port=*)
                ARG_UI_PORT="${1#--port=}"
                [[ -n $ARG_UI_PORT ]] || fail_usage "--port needs a port number."
                shift
                ;;
            -*)
                fail_usage "unknown option '$1'."
                ;;
            *)
                [[ -z $ARG_LISTEN_IP ]] || fail_usage "pass one LISTEN_IP at most."
                ARG_LISTEN_IP="$1"
                shift
                ;;
        esac
    done
}

fail_usage() {
    echo "error: $1" >&2
    echo "$USAGE" >&2
    exit 1
}

# Prints the value of KEY in .env, without the single quotes around it.
read_env_value() {
    local key="$1"
    [[ -f $ENV_FILE ]] || return 0
    sed -n -E "s/^$key='?([^']*)'?\$/\1/p" "$ENV_FILE"
}

# Sets LISTEN_IP and LISTEN_IP_SOURCE.
resolve_listen_ip() {
    if [[ -n $ARG_LISTEN_IP ]]; then
        LISTEN_IP="$ARG_LISTEN_IP"
        LISTEN_IP_SOURCE="the command line argument"
    elif [[ -n "$(read_env_value LISTEN_IP)" ]]; then
        LISTEN_IP="$(read_env_value LISTEN_IP)"
        LISTEN_IP_SOURCE="$ENV_FILE"
    else
        LISTEN_IP="$(detect_lan_ip)"
        LISTEN_IP_SOURCE="auto-detected from the network card that reaches the internet"
    fi
}

# Sets UI_PASSWORD from the command line, or else from .env.
resolve_ui_password() {
    UI_PASSWORD="${ARG_UI_PASSWORD:-$(read_env_value WINDOHBLOCK_UI_PASSWORD)}"
    if [[ -z $UI_PASSWORD ]]; then
        fail_usage "the web UI needs a password. Pass one with --ui-password."
    fi
    # .env keeps the password in single quotes, so that Docker Compose reads characters such as $ literally.
    if [[ $UI_PASSWORD == *"'"* || $UI_PASSWORD == *$'\n'* ]]; then
        fail_usage "the UI password cannot contain a single quote or a line break."
    fi
}

# Sets UI_PORT from the command line, or else from .env, or else to the default.
resolve_ui_port() {
    UI_PORT="${ARG_UI_PORT:-$(read_env_value WINDOHBLOCK_UI_PORT)}"
    UI_PORT="${UI_PORT:-$DEFAULT_UI_PORT}"
    # The base-10 prefix keeps a leading zero from making bash read the number as octal.
    if [[ ! $UI_PORT =~ ^[0-9]{1,5}$ ]] || ((10#$UI_PORT < 1 || 10#$UI_PORT > MAX_PORT)); then
        fail_usage "the UI port must be a number from 1 to $MAX_PORT, not '$UI_PORT'."
    fi
    UI_PORT="$((10#$UI_PORT))"
}

# Saves the settings that compose.yaml reads, readable by this user only because it holds the UI password.
write_env_file() {
    local listen_ip="$1"
    touch "$ENV_FILE"
    chmod 600 "$ENV_FILE"
    {
        echo "LISTEN_IP=$listen_ip"
        echo "WINDOHBLOCK_UI_PASSWORD='$UI_PASSWORD'"
        echo "WINDOHBLOCK_UI_PORT=$UI_PORT"
        # The UI runs as the owner of config/, so the files it rewrites keep their owner.
        echo "WINDOHBLOCK_UID=$(stat -c %u config)"
        echo "WINDOHBLOCK_GID=$(stat -c %g config)"
    } >"$ENV_FILE"
}

# Blocky forwards lookups to the router, so keep the upstream in config/blocky.yml on the default route's gateway.
update_blocky_upstream() {
    local gateway="$1"
    if [[ -z $gateway ]]; then
        echo "warning: no default route found, leaving the upstream in $BLOCKY_CONFIG unchanged." >&2
        return
    fi
    local escaped_gateway="${gateway//./\\.}"
    if grep -qE "^[[:space:]]*- $escaped_gateway\$" "$BLOCKY_CONFIG"; then
        echo "Router address: $gateway (already the upstream in $BLOCKY_CONFIG)."
        return
    fi
    sed -i -E "/^upstreams:/,/^blocking:/{s|^(\s*-\s*)[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+\$|\1$gateway|}" "$BLOCKY_CONFIG"
    echo "Router address: $gateway (set as the upstream in $BLOCKY_CONFIG)."
}

is_own_address() {
    ip -4 -o addr show | awk -v wanted="$1" '{ split($4, cidr, "/"); if (cidr[1] == wanted) found = 1 } END { exit !found }'
}

require_dig() {
    if command -v dig >/dev/null; then
        return
    fi
    echo "error: dig is missing. Install it with: sudo apt install dnsutils" >&2
    exit 1
}

require_docker_compose() {
    if docker compose version >/dev/null 2>&1; then
        return
    fi
    echo "error: Docker Compose is missing. Install it with: sudo apt install docker.io docker-compose-v2" >&2
    exit 1
}

render_boot_service() {
    sed -e "s|@REPO_DIR@|$PWD|g" -e "s|@DOCKER@|$(command -v docker)|g" "$SERVICE_NAME"
}

install_boot_service() {
    local service_unit
    service_unit="$(render_boot_service)"
    if [[ -f $SERVICE_PATH && "$(<"$SERVICE_PATH")" == "$service_unit" ]] && systemctl is-enabled --quiet "$SERVICE_NAME"; then
        return
    fi
    echo "Installing $SERVICE_PATH so windohblock starts at boot, which needs sudo."
    echo "$service_unit" | sudo tee "$SERVICE_PATH" >/dev/null
    sudo systemctl daemon-reload
    sudo systemctl enable "$SERVICE_NAME"
}

wait_for_answer() {
    local listen_ip="$1"
    local attempt
    local reply
    for ((attempt = 1; attempt <= ANSWER_ATTEMPTS; attempt++)); do
        reply="$(dig +time=1 +tries=1 "@$listen_ip" "$CHECK_NAME" || true)"
        # Any status, including NXDOMAIN for a blocked name, proves that Blocky answers.
        if [[ $reply == *"status: "* ]]; then
            return 0
        fi
        sleep 1
    done
    return 1
}

main() {
    require_dig
    require_docker_compose

    parse_arguments "$@"
    resolve_listen_ip
    resolve_ui_password
    resolve_ui_port
    local listen_ip="$LISTEN_IP"
    if ! is_own_address "$listen_ip"; then
        echo "error: '$listen_ip' is not an address of this machine. Run: $0 <LAN address>" >&2
        exit 1
    fi
    echo "Server address: $listen_ip ($LISTEN_IP_SOURCE)."
    write_env_file "$listen_ip"
    echo "$listen_ip" >"$ADDRESS_FILE"

    update_blocky_upstream "$(detect_gateway)"

    install_boot_service
    docker compose up -d --build

    if ! wait_for_answer "$listen_ip"; then
        echo "error: Blocky does not answer on $listen_ip. See: docker compose logs blocky" >&2
        exit 1
    fi
    echo "windohblock answers DNS lookups on $listen_ip."
    echo "On the Windows PC, copy setup-windows.ps1, uninstall-windows.ps1 and $ADDRESS_FILE into one folder, then run in an administrator PowerShell:"
    echo "  powershell -ExecutionPolicy Bypass -File .\\setup-windows.ps1"
    echo "setup-windows.ps1 reads the server address $listen_ip from $ADDRESS_FILE."
    echo "To point the PC at another address, pass it explicitly:"
    echo "  powershell -ExecutionPolicy Bypass -File .\\setup-windows.ps1 -DnsServer <server address>"
    # The UI address comes last, so that it stays in view below the build output.
    echo
    echo "Web UI: http://$listen_ip:$UI_PORT"
    echo "Edit the schedule and the blocked sites there, with any user name and the UI password."
}

main "$@"
