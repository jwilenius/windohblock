#!/usr/bin/env bash
# Starts windohblock on this server, installs windohblock.service so it starts at boot, and checks that Blocky answers
# DNS lookups.
#
# Usage: ./start-server.sh [LISTEN_IP]
#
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

cd "$(dirname "$0")"

detect_lan_ip() {
    ip -4 route get 1.1.1.1 2>/dev/null | awk '{ for (i = 1; i < NF; i++) if ($i == "src") { print $(i + 1); exit } }'
}

detect_gateway() {
    ip -4 route get 1.1.1.1 2>/dev/null | awk '{ for (i = 1; i < NF; i++) if ($i == "via") { print $(i + 1); exit } }'
}

# Sets LISTEN_IP and LISTEN_IP_SOURCE.
resolve_listen_ip() {
    if [[ $# -gt 0 ]]; then
        LISTEN_IP="$1"
        LISTEN_IP_SOURCE="the command line argument"
    elif [[ -f $ENV_FILE ]]; then
        LISTEN_IP="$(sed -n 's/^LISTEN_IP=//p' "$ENV_FILE")"
        LISTEN_IP_SOURCE="$ENV_FILE"
    else
        LISTEN_IP="$(detect_lan_ip)"
        LISTEN_IP_SOURCE="auto-detected from the network card that reaches the internet"
    fi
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

    resolve_listen_ip "$@"
    local listen_ip="$LISTEN_IP"
    if ! is_own_address "$listen_ip"; then
        echo "error: '$listen_ip' is not an address of this machine. Run: $0 <LAN address>" >&2
        exit 1
    fi
    echo "Server address: $listen_ip ($LISTEN_IP_SOURCE)."
    echo "LISTEN_IP=$listen_ip" >"$ENV_FILE"
    echo "$listen_ip" >"$ADDRESS_FILE"

    update_blocky_upstream "$(detect_gateway)"

    install_boot_service
    docker compose up -d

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
}

main "$@"
