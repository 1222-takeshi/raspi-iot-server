from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_journald_policy_has_explicit_bounds():
    config = (REPO_ROOT / "deploy/raspi-iot-server-journald.conf").read_text()

    assert "Storage=persistent" in config
    assert "SystemMaxUse=200M" in config
    assert "SystemKeepFree=1G" in config
    assert "RuntimeMaxUse=50M" in config
    assert "MaxRetentionSec=14day" in config


def test_service_sends_both_streams_to_journald_and_restarts():
    service = (REPO_ROOT / "deploy/raspi-iot-server.service").read_text()

    assert "Restart=on-failure" in service
    assert "StandardOutput=journal" in service
    assert "StandardError=journal" in service
    assert "SyslogIdentifier=raspi-iot-server" in service


def test_migration_script_has_dry_run_and_fail_fast_mode():
    script = (REPO_ROOT / "deploy/migrate-to-systemd.sh").read_text()
    setup = (REPO_ROOT / "deploy/setup.sh").read_text()

    assert "set -euo pipefail" in script
    assert '== "--dry-run"' in script
    assert "zzz-raspi-iot-server.conf" in script
    assert "zzz-raspi-iot-server.conf" in setup
    assert "capture_legacy_state" in script
    assert "LEGACY_ENV_FILE" in script
    assert "env -i" in script
    assert "legacy_pid_still_matches" in script
    assert "old_pid_count > 1" in script
    assert "port_pids" in script
    assert "systemctl_cmd stop" in script
    assert "systemctl_cmd restart systemd-journald" in script
    assert "wait_for_health" in script
    assert "Storage=persistent" in (REPO_ROOT / "deploy/raspi-iot-server-journald.conf").read_text()
