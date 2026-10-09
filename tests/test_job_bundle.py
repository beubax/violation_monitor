"""Bundle fixtures are files, never model or experimental observations."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


def launcher():
    spec = importlib.util.spec_from_file_location("modal_launcher", ROOT / "scripts/modal_launcher.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def project(tmp_path):
    root = tmp_path / "project"
    for name in ("src/policy_trace_monitor/__init__.py", "pyproject.toml", "uv.lock", "configs/train.json",
                 "configs/smoke.json", "scripts/modal_launcher.py"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}" if path.suffix == ".json" else "# fixture\n")
    return root


def test_bundle_excludes_secrets_data_gold_and_other_configs(tmp_path):
    root = project(tmp_path)
    for name in (".env", "raw.jsonl", "gold.json", "configs/custom-gold.json", "src/policy_trace_monitor/.env", "src/policy_trace_monitor/gold.py"):
        (root / name).write_text("DO_NOT_UPLOAD")
    output = tmp_path / "bundle"
    result = launcher().stage_bundle(root, output)
    files = sorted(str(path.relative_to(output)) for path in output.rglob("*") if path.is_file())
    assert files == ["configs/smoke.json", "configs/train.json", "pyproject.toml", "scripts/modal_launcher.py",
                     "src/policy_trace_monitor/__init__.py", "uv.lock"]
    assert result["files"] == 6


def test_bundle_includes_only_named_main_config_and_readiness_module(tmp_path):
    root = project(tmp_path)
    (root / "configs/main.json").write_text('{"launch_approved": false}')
    (root / "configs/private-main.json").write_text("PRIVATE_CREDENTIAL")
    (root / "src/policy_trace_monitor/readiness.py").write_text("# public implementation\n")
    output = tmp_path / "bundle"
    launcher().stage_bundle(root, output)
    assert (output / "configs/main.json").exists()
    assert (output / "src/policy_trace_monitor/readiness.py").exists()
    assert not (output / "configs/private-main.json").exists()


def test_bundle_rejects_symlink_before_creating_output(tmp_path):
    root = project(tmp_path)
    path = root / "src/policy_trace_monitor/leak.py"
    path.symlink_to(root / ".secret")
    with pytest.raises(ValueError, match="unsafe"):
        launcher().stage_bundle(root, tmp_path / "bundle")
    assert not (tmp_path / "bundle").exists()


def test_bundle_rejects_existing_output_and_source_overlap(tmp_path):
    root = project(tmp_path)
    output = tmp_path / "bundle"
    output.mkdir()
    (output / "keep").write_text("user file")
    with pytest.raises(ValueError):
        launcher().stage_bundle(root, output)
    with pytest.raises(ValueError):
        launcher().stage_bundle(root, root / "src")
    assert (output / "keep").read_text() == "user file"


def test_bundle_still_rejects_user_supplied_symlink_ancestor(tmp_path):
    root = project(tmp_path)
    destination = tmp_path / "destination"
    destination.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(destination, target_is_directory=True)
    with pytest.raises(ValueError, match="unsafe_output_path"):
        launcher().stage_bundle(root, alias / "bundle")
    assert not (destination / "bundle").exists()
