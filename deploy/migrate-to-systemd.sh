#!/usr/bin/env bash
# Replace the legacy nohup receiver with the tracked systemd service.
#
# Run from the repository checkout on the Raspberry Pi:
#   sudo bash deploy/migrate-to-systemd.sh
#
# Use --dry-run to inspect the commands without changing the host.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVER_DIR="${REPO_DIR}/server"
SERVICE_NAME="${SERVICE_NAME:-raspi-iot-server}"
SERVICE_FILE="${REPO_DIR}/deploy/raspi-iot-server.service"
JOURNAL_CONFIG="${REPO_DIR}/deploy/raspi-iot-server-journald.conf"
JOURNAL_TARGET="/etc/systemd/journald.conf.d/zzz-raspi-iot-server.conf"
SERVICE_TARGET="/etc/systemd/system/${SERVICE_NAME}.service"
PORT=8000
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:${PORT}/health}"
LEGACY_LOG="${LEGACY_LOG:-/tmp/iot-server.log}"
SERVICE_USER="${SERVICE_USER:-${SUDO_USER:-$(id -un)}}"
LEGACY_PID=""
LEGACY_USER=""
LEGACY_CWD=""
LEGACY_COMMAND_PREFIX=""
LEGACY_ARGS=""
LEGACY_ENV_FILE=""
LEGACY_LOG_TARGET=""
DRY_RUN=false

cleanup() {
    if [[ -n "$LEGACY_ENV_FILE" && -f "$LEGACY_ENV_FILE" ]]; then
        rm -f "$LEGACY_ENV_FILE"
    fi
}

trap cleanup EXIT

if [[ "${1:-}" == "--dry-run" ]]; then
    DRY_RUN=true
elif [[ $# -gt 0 ]]; then
    echo "Usage: $0 [--dry-run]" >&2
    exit 2
fi

if [[ ! -f "$SERVICE_FILE" || ! -f "$JOURNAL_CONFIG" ]]; then
    echo "Required deployment files are missing from ${REPO_DIR}/deploy" >&2
    exit 1
fi

if [[ ! "$SERVICE_USER" =~ ^[a-z_][a-z0-9_-]*$ ]]; then
    echo "SERVICE_USER contains unsupported characters: ${SERVICE_USER}" >&2
    exit 1
fi

run() {
    if "$DRY_RUN"; then
        printf '+'
        printf ' %q' "$@"
        printf '\n'
    else
        "$@"
    fi
}

systemctl_cmd() {
    run sudo systemctl "$@"
}

render_service_file() {
    local escaped_repo_dir
    escaped_repo_dir="$(printf '%s' "$REPO_DIR" | sed 's/[\/&]/\\&/g')"
    sed "s|/home/ubuntu/raspi-iot-server|${escaped_repo_dir}|g; s|User=ubuntu|User=${SERVICE_USER}|g" \
        "$SERVICE_FILE" | sudo tee "$SERVICE_TARGET" >/dev/null
}

legacy_pattern="uvicorn main:app --host 0.0.0.0 --port ${PORT}"

service_main_pid() {
    sudo systemctl show -p MainPID --value "$SERVICE_NAME" 2>/dev/null || echo 0
}

legacy_pids() {
    local cmd main_pid pid
    main_pid="$(service_main_pid)"
    sudo pgrep -f "$legacy_pattern" 2>/dev/null | while read -r pid; do
        [[ "$pid" == "$main_pid" ]] && continue
        cmd="$(sudo ps -o args= -p "$pid" 2>/dev/null || true)"
        [[ "$cmd" == *"$SERVER_DIR"* ]] || continue
        [[ "$cmd" == *"$legacy_pattern"* ]] || continue
        echo "$pid"
    done
}

port_pids() {
    sudo ss -H -ltnp "sport = :${PORT}" 2>/dev/null \
        | sed -n 's/.*pid=\([0-9][0-9]*\).*/\1/p' \
        | sort -u
}

contains_pid() {
    local pid_list="$1"
    local needle="$2"
    pid_list="${pid_list//$'\n'/ }"
    [[ " ${pid_list} " == *" ${needle} "* ]]
}

capture_legacy_state() {
    local pid="$1"
    local command_line stdout_target

    LEGACY_PID="$pid"
    LEGACY_USER="$(sudo ps -o user= -p "$pid" | xargs)"
    LEGACY_USER="${LEGACY_USER:-$SERVICE_USER}"
    LEGACY_CWD="$(sudo readlink -f "/proc/${pid}/cwd")"
    command_line="$(sudo ps -o args= -p "$pid" | sed 's/^[[:space:]]*//')"
    if [[ "$command_line" != *"uvicorn "* ]]; then
        echo "Could not safely identify the legacy command for PID ${pid}." >&2
        return 1
    fi
    LEGACY_COMMAND_PREFIX="${command_line%%uvicorn *}"
    if [[ ! "$LEGACY_COMMAND_PREFIX" =~ ^[a-zA-Z0-9_.:/=[:space:]-]+$ ]]; then
        echo "Legacy uvicorn executable path contains unsupported shell characters; refusing rollback capture." >&2
        return 1
    fi
    LEGACY_ARGS="${command_line#*uvicorn }"
    if [[ ! "$LEGACY_ARGS" =~ ^[a-zA-Z0-9_.:/=-]+([[:space:]]+[a-zA-Z0-9_.:/=-]+)*$ ]]; then
        echo "Legacy uvicorn arguments contain unsupported shell characters; refusing rollback capture." >&2
        return 1
    fi
    LEGACY_ENV_FILE="$(mktemp)"
    sudo cat "/proc/${pid}/environ" > "$LEGACY_ENV_FILE"
    chmod 600 "$LEGACY_ENV_FILE"
    stdout_target="$(sudo readlink "/proc/${pid}/fd/1" 2>/dev/null || true)"
    if [[ "$stdout_target" == /* ]]; then
        LEGACY_LOG_TARGET="$stdout_target"
    else
        LEGACY_LOG_TARGET="$LEGACY_LOG"
    fi
}

legacy_pid_still_matches() {
    local command_line
    command_line="$(sudo ps -o args= -p "$LEGACY_PID" 2>/dev/null || true)"
    [[ "$command_line" == *"$SERVER_DIR"* && "$command_line" == *"uvicorn ${LEGACY_ARGS}"* ]]
}

wait_for_legacy_exit() {
    local remaining
    for _ in $(seq 1 15); do
        remaining="$(legacy_pids || true)"
        [[ -z "$remaining" ]] && return 0
        sleep 1
    done
    echo "Legacy uvicorn process did not exit after 15 seconds: ${remaining}" >&2
    return 1
}

wait_for_health() {
    for _ in $(seq 1 15); do
        if curl --fail --silent --show-error "$HEALTH_URL" >/dev/null; then
            return 0
        fi
        sleep 2
    done
    return 1
}

rollback_legacy() {
    local env_args=()
    local entry

    echo "Restoring the legacy uvicorn process as ${LEGACY_USER}." >&2
    while IFS= read -r -d '' entry; do
        env_args+=("$entry")
    done < "$LEGACY_ENV_FILE"
    run sudo -u "$LEGACY_USER" env -i "${env_args[@]}" bash -c \
        "cd $(printf '%q' "$LEGACY_CWD") && setsid nohup ${LEGACY_COMMAND_PREFIX}uvicorn ${LEGACY_ARGS} >> $(printf '%q' "$LEGACY_LOG_TARGET") 2>&1 < /dev/null &"
}

if "$DRY_RUN"; then
    echo "Dry run: would install ${SERVICE_TARGET} and ${JOURNAL_TARGET}."
    echo "Dry run: would render the service for user ${SERVICE_USER} and checkout ${REPO_DIR}."
    echo "Dry run: would stop only matching legacy processes under ${SERVER_DIR}."
    systemctl_cmd daemon-reload
    systemctl_cmd restart systemd-journald
    systemctl_cmd start "$SERVICE_NAME"
    echo "Dry run: would wait for ${HEALTH_URL}, then enable ${SERVICE_NAME}."
    exit 0
fi

for command in curl pgrep ps sed sort ss sudo systemctl; do
    if ! command -v "$command" >/dev/null 2>&1; then
        echo "Required command is missing: ${command}" >&2
        exit 1
    fi
done

render_service_file
run sudo install -D -m 0644 "$JOURNAL_CONFIG" "$JOURNAL_TARGET"
run sudo install -d -m 2755 -o root -g systemd-journal /var/log/journal
run sudo systemd-tmpfiles --create --prefix=/var/log/journal
systemctl_cmd daemon-reload
systemctl_cmd restart systemd-journald

old_pids="$(legacy_pids || true)"
listener_pids="$(port_pids || true)"
service_pid="$(service_main_pid)"
old_pid_count=0
while read -r pid; do
    [[ -n "$pid" ]] && old_pid_count=$((old_pid_count + 1))
done <<< "$old_pids"
if (( old_pid_count > 1 )); then
    echo "Multiple matching legacy uvicorn processes found; refusing an ambiguous migration: ${old_pids}" >&2
    exit 1
fi
if (( old_pid_count == 1 )); then
    capture_legacy_state "$old_pids"
fi
unexpected_pids=""
for pid in $listener_pids; do
    if ! contains_pid "$old_pids" "$pid" && [[ "$pid" != "$service_pid" ]]; then
        unexpected_pids="${unexpected_pids} ${pid}"
    fi
done
if [[ -n "$unexpected_pids" ]]; then
    echo "Port ${PORT} is occupied by non-target process(es):${unexpected_pids}" >&2
    echo "Refusing to stop anything. Inspect with: sudo ss -ltnp 'sport = :${PORT}'" >&2
    exit 1
fi

if systemctl_cmd is-active --quiet "$SERVICE_NAME"; then
    if [[ -n "$old_pids" ]]; then
        echo "Both systemd and a legacy uvicorn process appear to be active; refusing to continue." >&2
        exit 1
    fi
    echo "${SERVICE_NAME} is already active; no process switch required."
else
    if [[ -n "$old_pids" ]]; then
        echo "Stopping legacy uvicorn process(es): ${old_pids}"
        while read -r pid; do
            [[ -z "$pid" ]] && continue
            if ! legacy_pid_still_matches; then
                echo "Legacy PID ${pid} changed before termination; refusing to kill it." >&2
                exit 1
            fi
            run sudo kill -TERM "$pid" 2>/dev/null || true
        done <<< "$old_pids"
        wait_for_legacy_exit
    fi

    if ! systemctl_cmd start "$SERVICE_NAME"; then
        echo "${SERVICE_NAME} failed to start; attempting legacy rollback." >&2
        systemctl_cmd stop "$SERVICE_NAME" || true
        if [[ -n "$old_pids" ]]; then
            if rollback_legacy && wait_for_health; then
                echo "Legacy process rollback completed successfully." >&2
            else
                echo "Legacy rollback did not become healthy; manual recovery is required." >&2
            fi
        else
            echo "No legacy process was running before migration; manual recovery is required." >&2
        fi
        exit 1
    fi
fi

if ! wait_for_health; then
    echo "${SERVICE_NAME} did not become healthy at ${HEALTH_URL}." >&2
    systemctl_cmd --no-pager --full status "$SERVICE_NAME" >&2 || true
    systemctl_cmd stop "$SERVICE_NAME" || true
    if [[ -n "$old_pids" ]]; then
        if rollback_legacy && wait_for_health; then
            echo "Legacy process rollback completed successfully." >&2
        else
            echo "Legacy rollback did not become healthy; manual recovery is required." >&2
        fi
    else
        echo "No legacy process was running before migration; manual recovery is required." >&2
    fi
    exit 1
fi

systemctl_cmd enable "$SERVICE_NAME"
echo "Migration complete. Logs: journalctl -u ${SERVICE_NAME}"
echo "Legacy log retained at ${LEGACY_LOG}; it is no longer written by the systemd service."
