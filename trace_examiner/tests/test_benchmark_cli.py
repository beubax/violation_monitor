import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_cli_help_and_bad_arguments_do_not_dispatch():
    for script in ("modal_benchmark.py", "publish_report.py"):
        path = ROOT / "scripts" / script
        help_result = subprocess.run([sys.executable, str(path), "--help"], capture_output=True, text=True)
        assert help_result.returncode == 0
        assert "usage:" in help_result.stdout
        invalid = subprocess.run([sys.executable, str(path), "--unknown"], capture_output=True, text=True)
        assert invalid.returncode == 2
        assert "usage:" in invalid.stderr


def test_result_directory_cannot_be_overwritten(tmp_path):
    existing = tmp_path / "existing"
    existing.mkdir()
    result = subprocess.run([sys.executable, str(ROOT / "scripts/modal_benchmark.py"), "--output", str(existing)],
                            capture_output=True, text=True)
    assert result.returncode == 2
    assert "refusing overwrite" in result.stderr
    assert list(existing.iterdir()) == []


def test_report_update_requires_existing_receipt(tmp_path):
    benchmark = tmp_path / "benchmark.json"
    benchmark.write_text("{}")
    result = subprocess.run([sys.executable, str(ROOT / "scripts/publish_report.py"),
        "--benchmark", str(benchmark), "--receipt", str(tmp_path / "new.json"),
        "--update-report", str(tmp_path / "missing.json")], capture_output=True, text=True)
    assert result.returncode == 2
    assert "existing report receipt" in result.stderr
