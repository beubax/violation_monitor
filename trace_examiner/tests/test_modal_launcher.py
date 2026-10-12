import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import date

import pytest

from test_job_bundle import launcher, ROOT
from test_train import checkpoint, config, prepared


def test_provider_mount_symlink_is_resolved_but_nested_symlinks_rejected(tmp_path):
    module = launcher()
    volume = tmp_path / "provider-volume"
    volume.mkdir()
    mount = tmp_path / "data"
    mount.symlink_to(volume, target_is_directory=True)
    folder = volume / "approved"
    folder.mkdir()
    actual = module.mounted_path(mount, "approved")
    assert actual == folder
    (folder / "manifest.json").write_text("{}")
    module.safe_file(actual / "manifest.json")
    control = module.mounted_path(mount, "control") / "smoke-001.json"
    module.safe_output(control)
    assert control == volume / "control/smoke-001.json"
    (volume / "redirect").symlink_to(folder, target_is_directory=True)
    with pytest.raises(ValueError, match="unsafe_output_path"):
        module.mounted_path(mount, "redirect")


def test_evaluation_upload_scope_ignores_other_splits_and_gold(tmp_path):
    from test_evaluate import config as eval_config
    value = eval_config()
    data = tmp_path / "data"
    prepared(data, value)
    (data / "train.jsonl").unlink()
    (data / "test.jsonl").symlink_to(tmp_path / "never-open")
    (data / "custom-gold.json").write_text("NEVER_UPLOAD")
    files = launcher().evaluation_upload_files(value, data, "validation", True)
    assert [p.name for p in files] == ["validation.jsonl", "split_manifest.json"]
    with pytest.raises(ValueError, match="approval"):
        launcher().evaluation_upload_files(value, data, "validation", False)


def test_evaluation_attempt_bounds_starts_reuses_verified_result_and_refuses_partial(tmp_path):
    from test_evaluate import config as eval_config
    from policy_trace_monitor.evaluate import validate_evaluation_inputs
    from policy_trace_monitor.train import file_hash
    module = launcher()
    value = eval_config()
    value["tracking"]["run_id"] = "eval-fixture"
    data, output, control = tmp_path / "data", tmp_path / "runs/eval-fixture", tmp_path / "control/eval-fixture.json"
    prepared(data, value)
    commits = []
    assert module.prepare_evaluation_attempt(value, data, "validation", output, control, 3, lambda: commits.append(1))["starts"] == 1
    assert not output.exists() and commits == [1]
    output.mkdir(parents=True)
    (output / "partial.json").write_text("private partial")
    with pytest.raises(ValueError, match="nonempty"):
        module.prepare_evaluation_attempt(value, data, "validation", output, control, 3, lambda: commits.append(1))
    (output / "partial.json").unlink()
    _, identities, _, _ = validate_evaluation_inputs(value, data, "validation")
    result = {"status": "complete", "run_id": "eval-fixture", "report_path": str(output / "report.json"),
              "predictions_path": str(output / "predictions.json"), "calibration_path": str(output / "calibration.json"), "output_dir": str(output)}
    for name in ("report.json", "predictions.json", "calibration.json", "coverage.json", "resolved_config.json"):
        (output / name).write_text("{}")
    (output / "run_manifest.json").write_text(json.dumps({"status": "complete", "run_id": "eval-fixture", "fingerprints": identities,
        "result": result, "files": {name: file_hash(output / name) for name in ("report.json", "predictions.json", "calibration.json", "coverage.json", "resolved_config.json")}}))
    assert module.prepare_evaluation_attempt(value, data, "validation", output, control, 3, lambda: pytest.fail("completed commit"))["result"] == result
    (output / "predictions.json").write_text("altered")
    with pytest.raises(ValueError, match="integrity"):
        module.prepare_evaluation_attempt(value, data, "validation", output, control, 3, lambda: None)


@pytest.mark.parametrize("path", ["../x", "/runs/x", "runs/x/../adapter", "runs/.secret", "runs/x\\calibration.json"])
def test_checkpoint_relative_paths_are_safe(path, tmp_path):
    with pytest.raises(ValueError, match="unsafe"):
        launcher().checkpoint_path(tmp_path, path)


def test_evaluation_preflight_is_local_and_requires_separate_scope_approval(tmp_path, monkeypatch, capsys):
    from test_evaluate import config as eval_config
    value = eval_config()
    data = tmp_path / "data"
    prepared(data, value)
    (data / "train.jsonl").unlink()
    launch_file, config_file = tmp_path / "launch.json", tmp_path / "evaluation.json"
    launch_file.write_text(json.dumps(approved()))
    config_file.write_text(json.dumps(value))
    args = ["preflight", "--mode", "evaluate", "--split", "validation", "--launch-config", str(launch_file),
            "--config-path", str(config_file), "--data-dir", str(data), "--data-subdir", "eval/validation",
            "--run-id", "eval-fixture", "--launch-approved"]
    monkeypatch.setitem(sys.modules, "modal", None)
    assert launcher().main(args) == 1
    assert "evaluation_input_approval" in capsys.readouterr().out
    assert launcher().main([*args, "--evaluation-input-approved"]) == 0
    assert "remote_unverified" in capsys.readouterr().out


def test_evaluation_start_budget_exhausts_without_populating_output(tmp_path):
    from test_evaluate import config as eval_config
    value = eval_config()
    value["tracking"]["run_id"] = "bounded-eval"
    data, output, control = tmp_path / "data", tmp_path / "runs/bounded-eval", tmp_path / "control/bounded-eval.json"
    prepared(data, value)
    for start in (1, 2, 3):
        assert launcher().prepare_evaluation_attempt(value, data, "validation", output, control, 3, lambda: None)["starts"] == start
    with pytest.raises(ValueError, match="start_budget"):
        launcher().prepare_evaluation_attempt(value, data, "validation", output, control, 3, lambda: None)
    assert not output.exists()


def approved():
    value = json.loads((ROOT / "configs/modal.json").read_text())
    value.update(launch_approved=True, resources_approved=True, data_approved=True,
                 model_download_approved=True, single_writer_confirmed=True, budget_approved=True,
                 account="operator-confirmed-fixture", profile="fixture", environment="fixture",
                 data_volume="fixture-data", checkpoint_volume="fixture-checkpoints",
                 purpose="local validator fixture", remaining_envelope_usd=20,
                 gpu_rate_usd_per_hour=.8, other_cost_allowance_usd=2, rates_checked_at=date.today().isoformat())
    return value


def test_default_config_fails_closed_without_importing_modal():
    module = launcher()
    with pytest.raises(ValueError, match="approval"):
        module.validate_launch(json.loads((ROOT / "configs/modal.json").read_text()))


def test_full_epoch_timeout_requires_single_start_and_budget():
    settings = {**approved(), "full_epoch_approved": True, "timeout": 28800, "max_starts": 1,
                "remaining_envelope_usd": 9, "other_cost_allowance_usd": 2}
    assert launcher().validate_launch(settings)["potential_charge_usd"] < 9
    for change in ({"full_epoch_approved": False}, {"max_starts": 2}, {"timeout": 28801},
                   {"remaining_envelope_usd": 7}, {"other_cost_allowance_usd": 1}):
        with pytest.raises(ValueError):
            launcher().validate_launch({**settings, **change})


def test_one_hour_evaluation_requires_single_start_and_budget():
    settings = {**approved(), "evaluation_approved": True, "timeout": 3600, "max_starts": 1,
                "remaining_envelope_usd": 3, "other_cost_allowance_usd": .5}
    assert launcher().validate_launch(settings)["potential_charge_usd"] == 1.4333
    for change in ({"evaluation_approved": False}, {"max_starts": 2}, {"timeout": 3601},
                   {"remaining_envelope_usd": 1}, {"other_cost_allowance_usd": .1},
                   {"full_epoch_approved": True}):
        with pytest.raises(ValueError):
            launcher().validate_launch({**settings, **change})


def test_evaluation_approval_cannot_extend_training(tmp_path, capsys):
    value = config()
    data = tmp_path / "data"
    prepared(data, value)
    launch = {**approved(), "evaluation_approved": True, "timeout": 3600, "max_starts": 1,
              "remaining_envelope_usd": 3, "other_cost_allowance_usd": .5}
    launch_file, config_file = tmp_path / "launch.json", tmp_path / "train.json"
    launch_file.write_text(json.dumps(launch))
    config_file.write_text(json.dumps(value))
    assert launcher().main(["preflight", "--launch-config", str(launch_file), "--config-path", str(config_file),
                            "--data-dir", str(data), "--data-subdir", "train-validation",
                            "--run-id", "not-evaluation", "--launch-approved"]) == 1
    assert "evaluation_approval_requires_evaluation_mode" in capsys.readouterr().out


def test_full_epoch_approval_cannot_extend_a_smoke(tmp_path, capsys):
    value = config(True)
    data = tmp_path / "data"
    prepared(data, value)
    launch = {**approved(), "full_epoch_approved": True, "timeout": 28800, "max_starts": 1,
              "remaining_envelope_usd": 9}
    launch_path, config_path = tmp_path / "launch.json", tmp_path / "smoke.json"
    launch_path.write_text(json.dumps(launch))
    config_path.write_text(json.dumps(value))
    assert launcher().main(["preflight", "--launch-config", str(launch_path), "--config-path", str(config_path),
                            "--data-dir", str(data), "--data-subdir", "train", "--run-id", "fixture",
                            "--launch-approved"]) == 1
    assert "full_epoch_requires_main_training" in capsys.readouterr().out


@pytest.mark.parametrize("key,value", [("account", None), ("data_volume", None), ("timeout", 1801),
    ("max_starts", 4), ("retries", 1), ("gpu", "A100"), ("image", "pytorch/pytorch:latest"),
    ("single_writer_confirmed", False), ("remaining_envelope_usd", 0)])
def test_unresolved_or_unbounded_launch_rejected(key, value):
    settings = approved()
    settings[key] = value
    with pytest.raises(ValueError):
        launcher().validate_launch(settings)


@pytest.mark.parametrize("value", ["../test", "/test", ".hidden", "train/../test", "a\\b", ""])
def test_remote_paths_fail_closed(value):
    with pytest.raises(ValueError, match="unsafe"):
        launcher().safe_subdir(value)


def test_import_help_version_and_default_never_import_modal():
    code = "import runpy, sys; sys.modules['modal'] = None; sys.argv = ['launcher']; runpy.run_path('scripts/modal_launcher.py', run_name='__main__')"
    for tail in ([], ["--help"], ["--version"], ["--unknown"]):
        actual = code.replace("['launcher']", repr(["launcher", *tail]))
        result = subprocess.run([sys.executable, "-c", actual], cwd=ROOT, capture_output=True, text=True)
        assert result.returncode == (2 if tail == ["--unknown"] else 0), result.stdout + result.stderr
        assert "Traceback" not in result.stdout + result.stderr


def test_attempt_ledger_stays_outside_output_and_exhausts_before_loading(tmp_path):
    module = launcher()
    value = config(True)
    value["tracking"]["run_id"] = "stable"
    data = tmp_path / "data"
    prepared(data, value)
    output = tmp_path / "runs/stable"
    control = tmp_path / "control/stable.json"
    commits = []
    attempt = module.prepare_training_attempt(value, data, output, control, 3, lambda: commits.append(1))
    assert attempt["resume_from"] is None and attempt["starts"] == 1
    assert not output.exists() and json.loads(control.read_text())["starts"] == 1 and commits == [1]
    control.write_text(json.dumps({**json.loads(control.read_text()), "starts": 3}))
    with pytest.raises(ValueError, match="start_budget"):
        module.prepare_training_attempt(value, data, output, control, 3, lambda: commits.append(1))
    assert commits == [1]


def test_attempt_selects_newest_verified_and_rejects_nonempty_without_checkpoint(tmp_path):
    module = launcher()
    from policy_trace_monitor.train import validate_training_inputs
    value = config(True)
    value["tracking"]["run_id"] = "stable"
    data = tmp_path / "data"
    prepared(data, value)
    _, fingerprints = validate_training_inputs(value, data)
    output = tmp_path / "runs/stable"
    module.prepare_training_attempt(value, data, output, tmp_path / "control/stable.json", 3, lambda: None)
    output.mkdir(parents=True)
    (output / "run_manifest.json").write_text(json.dumps({"run_id": "stable", "fingerprints": fingerprints, "status": "running"}))
    with pytest.raises(ValueError, match="verified_checkpoint"):
        module.prepare_training_attempt(value, data, output, tmp_path / "control/stable.json", 3, lambda: None)
    checkpoint(output / "checkpoint-10", fingerprints)
    checkpoint(output / "checkpoint-20", fingerprints, 20)
    checkpoint(output / "checkpoint-30", fingerprints, 30)
    (output / "checkpoint-30/optimizer.pt").write_bytes(b"corruption")
    actual = module.prepare_training_attempt(value, data, output, tmp_path / "control/stable.json", 3, lambda: None)
    assert actual["resume_from"] == output / "checkpoint-20"


def test_completed_attempt_returns_result_without_count_or_loading(tmp_path):
    module = launcher()
    from policy_trace_monitor.train import validate_training_inputs
    value = config(True)
    value["tracking"]["run_id"] = "stable"
    data = tmp_path / "data"
    prepared(data, value)
    _, fingerprints = validate_training_inputs(value, data)
    output = tmp_path / "runs/stable"
    output.mkdir(parents=True)
    result = {"status": "complete", "run_id": "stable", "global_step": 20}
    (output / "run_manifest.json").write_text(json.dumps({"run_id": "stable", "fingerprints": fingerprints, "status": "complete", "result": result}))
    actual = module.prepare_training_attempt(value, data, output, tmp_path / "control/stable.json", 3, lambda: pytest.fail("commit on completed run"))
    assert actual["result"] == result and not (tmp_path / "control").exists()


def test_scoped_upload_sources_never_read_test_and_require_approval(tmp_path):
    module = launcher()
    value = config(True)
    data = tmp_path / "data"
    prepared(data, value)
    (data / "test.jsonl").symlink_to(tmp_path / "never-read")
    assert [path.name for path in module.training_upload_files(value, data, True)] == ["train.jsonl", "validation.jsonl", "split_manifest.json"]
    with pytest.raises(ValueError, match="approval"):
        module.training_upload_files(value, data, False)


def test_actual_sdk_lazy_definition_does_not_build_or_resolve_resources(tmp_path):
    pytest.importorskip("modal")
    module = launcher()
    bundle = tmp_path / "bundle"
    module.stage_bundle(ROOT, bundle)
    app, function, volumes = module.create_app(approved(), bundle)
    assert app.app_id is None and not function._is_hydrated
    assert set(volumes) == {"/data", "/checkpoints"}


def test_ledger_commit_failure_prevents_attempt_and_preserves_start_count(tmp_path):
    value = config(True)
    value["tracking"]["run_id"] = "stable"
    data = tmp_path / "data"
    prepared(data, value)
    control = tmp_path / "control/stable.json"
    def failed_commit():
        raise OSError("private dependency details")
    with pytest.raises(OSError):
        launcher().prepare_training_attempt(value, data, tmp_path / "runs/stable", control, 3, failed_commit)
    assert json.loads(control.read_text())["starts"] == 1
    assert not (tmp_path / "runs/stable").exists()


def test_attempt_rejects_symlinked_metrics_before_reusing_checkpoint(tmp_path):
    from policy_trace_monitor.train import validate_training_inputs
    value = config(True)
    value["tracking"]["run_id"] = "stable"
    data = tmp_path / "data"
    prepared(data, value)
    module = launcher()
    output, control = tmp_path / "runs/stable", tmp_path / "control/stable.json"
    module.prepare_training_attempt(value, data, output, control, 3, lambda: None)
    _, fingerprints = validate_training_inputs(value, data)
    checkpoint(output / "checkpoint-10", fingerprints)
    (output / "run_manifest.json").write_text(json.dumps({"run_id": "stable", "fingerprints": fingerprints, "status": "running"}))
    (output / "metrics.jsonl").symlink_to(tmp_path / "private")
    with pytest.raises(ValueError, match="unsafe"):
        module.prepare_training_attempt(value, data, output, control, 3, lambda: None)
    assert json.loads(control.read_text())["starts"] == 1


def test_preflight_runs_without_modal_and_unknown_flags_are_sanitized(tmp_path, capsys):
    module = launcher()
    value = config(True)
    data = tmp_path / "data"
    prepared(data, value)
    launch_path, config_path = tmp_path / "launch.json", tmp_path / "train.json"
    launch_path.write_text(json.dumps(approved()))
    config_path.write_text(json.dumps(value))
    args = ["preflight", "--launch-config", str(launch_path), "--config-path", str(config_path),
            "--data-dir", str(data), "--data-subdir", "approved/train", "--run-id", "stable", "--launch-approved"]
    previous = sys.modules.get("modal", "missing")
    sys.modules["modal"] = None
    try:
        assert module.main(args) == 0
    finally:
        if previous == "missing":
            del sys.modules["modal"]
        else:
            sys.modules["modal"] = previous
    assert "remote_unverified" in capsys.readouterr().out
    with pytest.raises(SystemExit) as raised:
        module.main(args + ["--typo-secret", "PRIVATE_VALUE"])
    output = capsys.readouterr()
    assert raised.value.code == 2 and "PRIVATE_VALUE" not in output.out + output.err


def test_public_model_download_is_pinned_safetensors_only_and_committed(tmp_path, monkeypatch):
    pytest.importorskip("huggingface_hub")
    import huggingface_hub
    captured = []
    def download(**kwargs):
        captured.append(kwargs)
    monkeypatch.setattr(huggingface_hub, "snapshot_download", download)
    commits = []
    launcher().download_public_model(config(True), tmp_path / "cache", lambda: commits.append(1))
    assert captured[0]["repo_id"] == "Qwen/Qwen3-4B-Instruct-2507"
    assert captured[0]["revision"] == "cdbee75f17c01a7cc42f958dc650907174af0554"
    assert captured[0]["token"] is False and captured[0]["max_workers"] == 2
    assert "*.safetensors" in captured[0]["allow_patterns"]
    assert not any(pattern.endswith((".bin", ".py", ".pt")) for pattern in captured[0]["allow_patterns"])
    assert commits == [1]


def test_remote_runtime_preflight_refuses_cpu_before_assets(tmp_path):
    pytest.importorskip("torch")
    import torch
    if torch.cuda.is_available():
        pytest.skip("CPU refusal test requires CPU host")
    with pytest.raises(ValueError, match="cuda"):
        launcher().remote_runtime_preflight()


@pytest.mark.parametrize("builtin_timeout", [False, True])
def test_result_recognizes_pinned_sdk_pending_exception(tmp_path, monkeypatch, capsys, builtin_timeout):
    modal = pytest.importorskip("modal")
    receipt = tmp_path / "receipt.json"
    receipt.write_text(json.dumps({"app_id": "ap-fixture", "call_id": "fc-fixture", "profile": "fixture", "environment": "fixture"}))
    class Pending:
        def get(self, timeout):
            assert timeout == 0
            raise TimeoutError() if builtin_timeout else modal.exception.TimeoutError()
    monkeypatch.setattr(modal.FunctionCall, "from_id", lambda identity: Pending())
    assert launcher().main(["result", "--receipt", str(receipt)]) == 0
    assert 'status: "pending"' in capsys.readouterr().out


def test_launch_resolves_only_its_generated_temporary_bundle(tmp_path, monkeypatch, capsys):
    module = launcher()
    value = config(True)
    data = tmp_path / "data"
    prepared(data, value)
    settings, training_config = tmp_path / "launch.json", tmp_path / "train.json"
    settings.write_text(json.dumps(approved()))
    training_config.write_text(json.dumps(value))
    temporary_root = tmp_path / "temporary-root"
    temporary_root.mkdir()
    alias = tmp_path / "symlink-temporary-root"
    alias.symlink_to(temporary_root, target_is_directory=True)
    original_temporary_directory = module.tempfile.TemporaryDirectory
    monkeypatch.setattr(module.tempfile, "TemporaryDirectory",
                        lambda prefix: original_temporary_directory(prefix=prefix, dir=alias))
    staged = []
    def stop_before_cloud(launch, bundle):
        staged.append(bundle)
        assert (bundle / "uv.lock").is_file()
        assert bundle == bundle.resolve()
        raise ValueError("local_stop_before_cloud")
    monkeypatch.setattr(module, "create_app", stop_before_cloud)
    assert module.main(["launch", "--launch-config", str(settings), "--config-path", str(training_config),
                        "--data-dir", str(data), "--data-subdir", "approved/train", "--run-id", "stable",
                        "--receipt", str(tmp_path / "receipt.json"), "--launch-approved"]) == 1
    assert len(staged) == 1
    assert 'error: "local_stop_before_cloud"' in capsys.readouterr().out


@pytest.mark.parametrize("secret,exit_code", [("approved-existing-secret", 0), (None, 1)])
def test_online_preflight_requires_named_secret_without_local_key(tmp_path, monkeypatch, capsys, secret, exit_code):
    monkeypatch.delenv("WANDB_API_KEY", raising=False)
    monkeypatch.setitem(sys.modules, "modal", None)
    module = launcher()
    value = config(True)
    value["tracking"].update(mode="online", project="approved", entity="team", private_project_approved=True)
    data = tmp_path / "data"
    prepared(data, value)
    settings, training_config = tmp_path / "launch.json", tmp_path / "train.json"
    settings.write_text(json.dumps({**approved(), "wandb_secret": secret}))
    training_config.write_text(json.dumps(value))
    assert module.main(["preflight", "--launch-config", str(settings), "--config-path", str(training_config),
                        "--data-dir", str(data), "--data-subdir", "approved/train", "--run-id", "stable",
                        "--launch-approved"]) == exit_code
    output = capsys.readouterr().out
    assert ("remote_unverified" if secret else "approved_online_secret_required") in output


def test_online_upload_file_validation_can_use_internal_configuration_only_boundary(tmp_path, monkeypatch):
    monkeypatch.delenv("WANDB_API_KEY", raising=False)
    value = config(True)
    value["tracking"].update(mode="online", project="approved", entity="team", private_project_approved=True)
    data = tmp_path / "data"
    prepared(data, value)
    assert [path.name for path in launcher().training_upload_files(value, data, True, require_credentials=False)] == [
        "train.jsonl", "validation.jsonl", "split_manifest.json"]
    with pytest.raises(ValueError, match="credentials"):
        launcher().training_upload_files(value, data, True)
