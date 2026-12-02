import json
import subprocess
import sys
from pathlib import Path

from petitplanet_zero.simulation import render_frame


ROOT = Path(__file__).resolve().parents[1]


def _replay(*arguments):
    return subprocess.run([sys.executable, "-B", "tools/replay.py", *arguments], cwd=ROOT,
                          capture_output=True, text=True, encoding="utf-8", timeout=40)


def test_built_in_replay_verifies_opening_updates_server_and_authentication_screens():
    result = _replay()
    assert result.returncode == 0, result.stdout + result.stderr
    for name in ("opening", "server", "authentication"):
        assert f"PASS scenario={name}" in result.stdout
    assert result.stdout.count("notification state=READY") == 1
    assert "開始遊戲" not in result.stdout


def test_replay_reads_local_image_manifest_and_injects_capture_loss(tmp_path):
    render_frame("closed").save(tmp_path / "未開放.png")
    render_frame("ready").save(tmp_path / "已開放.png")
    manifest = tmp_path / "frames.json"
    manifest.write_text(json.dumps([
        {"image": "未開放.png", "repeat": 2},
        {"image": "已開放.png", "repeat": 2},
        {"unavailable": True},
        {"image": "已開放.png", "repeat": 2},
    ], ensure_ascii=False), encoding="utf-8")
    result = _replay("--manifest", str(manifest))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "state from=READY to=PAUSED" in result.stdout
    assert "state from=PAUSED to=READY" in result.stdout
    assert result.stdout.count("notification state=READY") == 1
    assert "未開放.png" not in result.stdout


def test_acceptance_reports_a_button_regression_with_a_failing_exit_code(tmp_path):
    render_frame("closed").save(tmp_path / "sample.png")
    suite = tmp_path / "suite.yaml"
    definition = """
client_area: [0, 0, 768, 432]
cases:
  closed:
    states: [SEARCHING, CLOSED, STOPPED]
    ready_notifications: 0
    frames:
      - {image: sample.png, button: EXPECTATION}
"""
    args = ("--acceptance", str(suite), "--samples-dir", str(tmp_path),
            "--config", "config/roi.example.yaml", "--states", "config/states.example.yaml")
    suite.write_text(definition.replace("EXPECTATION", "null"), encoding="utf-8")
    result = _replay(*args)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS acceptance=closed" in result.stdout

    suite.write_text(definition.replace("EXPECTATION", "[100, 100]"), encoding="utf-8")
    result = _replay(*args)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "button expected [100, 100], got []" in result.stdout


def test_authentication_cli_retries_once_with_synthetic_credentials():
    result = subprocess.run([sys.executable, "-B", "-m", "petitplanet_zero.auth.mock", "--scenario", "retry"],
                            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=25)
    assert result.returncode == 0, result.stderr
    assert "to=AUTH_COOLDOWN" in result.stderr
    assert "notification state=AUTH_SUCCESS" in result.stderr
    assert "submissions=2" in result.stderr
