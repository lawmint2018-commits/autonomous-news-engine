"""Deploy throttle tests (2026-11-29).

``scripts/check_deploy_throttle.py`` bounds the total deploy rate
(90-minute minimum gap between successful deploys -> worst case
16/day = 496/month, under the 500/month Cloudflare Pages free-tier
cap) no matter how often the Deploy workflow is triggered. All
tests are local: the script is loaded from the repo path and its
pure decision function is exercised directly, plus the CLI's
GITHUB_OUTPUT contract.
"""

import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = PROJECT_ROOT / "scripts" / "check_deploy_throttle.py"


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "check_deploy_throttle", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_record(path, deployed_at):
    path.write_text(json.dumps({"deployed_at": deployed_at,
                                "id": "test-id",
                                "project": "usnews7"}) + "\n",
                    encoding="utf-8")


NOW = datetime(2026, 11, 29, 18, 0, 0, tzinfo=timezone.utc)


def test_recent_deploy_is_throttled(tmp_path):
    mod = _load_script()
    record = tmp_path / "last_deploy.json"
    _write_record(record, "2026-11-29T17:30:00+00:00")  # 30 min ago
    assert mod.should_throttle(record, 90, now=NOW) is True


def test_old_deploy_proceeds(tmp_path):
    mod = _load_script()
    record = tmp_path / "last_deploy.json"
    _write_record(record, "2026-11-29T15:00:00+00:00")  # 3 h ago
    assert mod.should_throttle(record, 90, now=NOW) is False


def test_boundary_90_minutes_proceeds(tmp_path):
    mod = _load_script()
    record = tmp_path / "last_deploy.json"
    _write_record(record, "2026-11-29T16:30:00+00:00")  # exactly 90 min
    assert mod.should_throttle(record, 90, now=NOW) is False
    _write_record(record, "2026-11-29T16:30:01+00:00")  # 89 min 59 s
    assert mod.should_throttle(record, 90, now=NOW) is True


def test_missing_record_proceeds(tmp_path):
    mod = _load_script()
    assert mod.should_throttle(tmp_path / "no-such.json", 90,
                               now=NOW) is False


def test_unparseable_record_proceeds(tmp_path):
    mod = _load_script()
    record = tmp_path / "last_deploy.json"
    record.write_text("{not json", encoding="utf-8")
    assert mod.should_throttle(record, 90, now=NOW) is False
    record.write_text(json.dumps({"id": "x"}) + "\n", encoding="utf-8")
    assert mod.should_throttle(record, 90, now=NOW) is False
    record.write_text(json.dumps({"deployed_at": "yesterday"}) + "\n",
                      encoding="utf-8")
    assert mod.should_throttle(record, 90, now=NOW) is False


def test_z_suffix_and_naive_timestamps(tmp_path):
    mod = _load_script()
    record = tmp_path / "last_deploy.json"
    _write_record(record, "2026-11-29T17:30:00Z")  # 30 min ago, Z suffix
    assert mod.should_throttle(record, 90, now=NOW) is True
    _write_record(record, "2026-11-29T17:30:00")  # naive: read as UTC
    assert mod.should_throttle(record, 90, now=NOW) is True


def test_cli_writes_github_output_and_exits_zero(tmp_path, monkeypatch):
    record = tmp_path / "last_deploy.json"
    _write_record(record, "2026-11-29T17:30:00+00:00")
    out = tmp_path / "github_output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--deploy-json", str(record),
         "--min-minutes", "90", "--now", "2026-11-29T18:00:00+00:00"],
        capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert "throttled=true" in proc.stdout
    assert "throttled=true" in out.read_text(encoding="utf-8")


def test_cli_missing_record_proceeds(tmp_path):
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--deploy-json",
         str(tmp_path / "no-such.json"), "--min-minutes", "90",
         "--now", "2026-11-29T18:00:00+00:00"],
        capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert "throttled=false" in proc.stdout
