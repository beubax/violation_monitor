"""Actual offline SDK records; no trace text or credentials are sent to SDK."""
import importlib
import json
from pathlib import Path

import pytest


def tracking():
    return importlib.import_module("policy_trace_monitor.tracking")


def test_allowlisted_payload_excludes_trace_secrets_and_nonfinite():
    payload = tracking().metric_payload({"loss": 1.2, "learning_rate": .0001, "grad_norm": 2.,
                                         "trace": "private", "WANDB_API_KEY": "secret", "eval_loss": float("nan"),
                                         "loss_extra": 9, "train_loss": 1.1, "epoch": .5}, 10)
    assert payload == {"loss": 1.2, "learning_rate": .0001, "grad_norm": 2., "train_loss": 1.1, "epoch": .5, "optimizer_step": 10}


def test_online_requires_explicit_project_approval_and_credentials(monkeypatch):
    monkeypatch.delenv("WANDB_API_KEY", raising=False)
    with pytest.raises(ValueError, match="online_tracking"):
        tracking().validate_tracking({"mode": "online", "project": None, "entity": None})
    with pytest.raises(ValueError, match="credentials"):
        tracking().validate_tracking({"mode": "online", "project": "approved", "entity": "team", "private_project_approved": True})


def test_configuration_only_online_validation_keeps_privacy_and_runtime_credentials(monkeypatch, tmp_path):
    monkeypatch.delenv("WANDB_API_KEY", raising=False)
    settings = {"mode": "online", "project": "approved", "entity": "team", "private_project_approved": True}
    tracking().validate_tracking(settings, require_credentials=False)
    with pytest.raises(ValueError, match="private_project_approval"):
        tracking().validate_tracking({**settings, "private_project_approved": False}, require_credentials=False)
    with pytest.raises(ValueError, match="credentials"):
        tracking().Recorder(tmp_path / "output", settings, {"run_id": "logical", "segments": []})
    assert not (tmp_path / "output").exists()


def test_disabled_tracking_local_metrics_and_persistence(tmp_path):
    commits = []
    recorder = tracking().Recorder(tmp_path, {"mode": "disabled"}, {"run_id": "logical", "segments": []}, persist=lambda: commits.append(True))
    recorder.log({"loss": 1.5, "trace": "private"}, 10)
    recorder.finish()
    row = json.loads((tmp_path / "metrics.jsonl").read_text())
    assert row == {"loss": 1.5, "optimizer_step": 10, **recorder.provenance}
    assert commits
    assert not (tmp_path / "wandb").exists()


def test_actual_offline_sdk_segments_preserve_logical_identity(tmp_path, monkeypatch):
    pytest.importorskip("wandb", reason="install training extra for actual offline SDK test")
    module = tracking()
    manifest = {"run_id": "logical-unit-identity", "segments": []}
    settings = {"mode": "offline", "project": "local-validation", "entity": None, "group": "unit"}
    monkeypatch.setenv("WANDB_CONFIG", '{"unallowed":"must-not-record"}')
    monkeypatch.setenv("WANDB_CONSOLE", "redirect")
    for resume_step in (0, 10):
        recorder = module.Recorder(tmp_path, settings, manifest, resumed_step=resume_step,
                                   config={"track_id": "published", "learning_rate": .0001, "trace": "must-not-record"})
        assert recorder.sdk_process is not None and recorder.sdk_process.is_alive()
        recorder.log({"loss": 1.2, "learning_rate": .0001}, resume_step + 10)
        recorder.finish()
    ledger = json.loads((tmp_path / "run_manifest.json").read_text())
    assert ledger["run_id"] == "logical-unit-identity"
    assert len(ledger["segments"]) == 2
    assert [s["resumed_step"] for s in ledger["segments"]] == [0, 10]
    assert len({s["sdk_run_id"] for s in ledger["segments"]}) == 2
    for segment in ledger["segments"]:
        files = list(Path(segment["directory"]).rglob("*.wandb"))
        assert len(files) == 1
        from wandb.sdk.internal.datastore import DataStore
        from wandb.proto.wandb_internal_pb2 import Record
        store = DataStore()
        store.open_for_scan(str(files[0]))
        history, configs = [], []
        while data := store.scan_data():
            record = Record()
            record.ParseFromString(data)
            if record.HasField("run"):
                configs.extend(record.run.config.update)
            if record.HasField("history"):
                history.append({".".join(item.nested_key) if item.nested_key else item.key: json.loads(item.value_json)
                                for item in record.history.item})
        store.close()
        assert any(item.key == "track_id" and json.loads(item.value_json) == "published" for item in configs)
        assert any(row.get("loss") == 1.2 and row.get("optimizer_step") == segment["resumed_step"] + 10 for row in history)
        for path in Path(segment["directory"]).rglob("*"):
            if path.is_file():
                assert b"must-not-record" not in path.read_bytes()
    records = list(map(json.loads, (tmp_path / "metrics.jsonl").read_text().splitlines()))
    assert [row["optimizer_step"] for row in records] == [10, 20]
    assert len({row["segment_id"] for row in records}) == 2


def unavailable_worker(events, responses, init_args):
    responses.put({"operation": "init", "type": "RuntimeError"})


def hung_worker(events, responses, init_args):
    import threading
    threading.Event().wait()


def ready_then_hung_worker(events, responses, init_args):
    responses.put({"ready": True})
    import threading
    threading.Event().wait()


def killed_during_finish_worker(events, responses, init_args):
    import os
    import signal
    responses.put({"ready": True})
    while True:
        operation, payload = events.get()
        if operation == "finish":
            os.kill(os.getpid(), signal.SIGTERM)


def test_worker_killed_during_finish_records_outage_and_retains_local_metrics(tmp_path, monkeypatch):
    monkeypatch.setattr(tracking(), "_sdk_worker", killed_during_finish_worker)
    recorder = tracking().Recorder(tmp_path, {"mode": "offline"}, {"run_id": "identity", "segments": []})
    process = recorder.sdk_process
    assert process is not None and process.is_alive()
    recorder.log({"loss": 1.}, 10)
    recorder.finish()
    assert process.exitcode is not None and process.exitcode < 0
    assert recorder.sdk_process is None
    manifest = json.loads((tmp_path / "run_manifest.json").read_text())
    assert manifest.get("tracking_errors", []) == [{"operation": "finish", "type": "WorkerExited"}]
    assert json.loads((tmp_path / "metrics.jsonl").read_text())["optimizer_step"] == 10


def test_sdk_failure_is_recorded_without_losing_local_metrics(tmp_path, monkeypatch):
    monkeypatch.setattr(tracking(), "_sdk_worker", unavailable_worker)
    recorder = tracking().Recorder(tmp_path, {"mode": "offline", "project": "unit"}, {"run_id": "identity", "segments": []})
    recorder.log({"loss": 1.}, 10)
    recorder.finish()
    assert json.loads((tmp_path / "metrics.jsonl").read_text())["loss"] == 1.
    manifest = json.loads((tmp_path / "run_manifest.json").read_text())
    assert manifest["tracking_errors"] == [{"operation": "init", "type": "RuntimeError"}]
    assert "private data" not in (tmp_path / "run_manifest.json").read_text()


def test_tracking_worker_timeout_is_bounded_and_local_metrics_survive(tmp_path, monkeypatch):
    monkeypatch.setattr(tracking(), "_sdk_worker", hung_worker)
    monkeypatch.setattr(tracking(), "SDK_WAIT_SECONDS", .2)
    recorder = tracking().Recorder(tmp_path, {"mode": "offline", "project": "unit"}, {"run_id": "identity", "segments": []})
    recorder.log({"loss": 1.}, 10)
    recorder.finish()
    assert recorder.sdk_process is None
    manifest = json.loads((tmp_path / "run_manifest.json").read_text())
    assert manifest["tracking_errors"] == [{"operation": "init", "type": "TimeoutError"}]
    assert json.loads((tmp_path / "metrics.jsonl").read_text())["optimizer_step"] == 10


def test_worker_finish_timeout_and_backpressure_fail_soft(tmp_path, monkeypatch):
    monkeypatch.setattr(tracking(), "_sdk_worker", ready_then_hung_worker)
    monkeypatch.setattr(tracking(), "SDK_WAIT_SECONDS", 2)
    for reason in ("finish", "queue"):
        output = tmp_path / reason
        recorder = tracking().Recorder(output, {"mode": "offline"}, {"run_id": "identity", "segments": []})
        assert recorder.sdk_process.is_alive()
        monkeypatch.setattr(tracking(), "SDK_WAIT_SECONDS", .2)
        for step in range(1, 11 if reason == "queue" else 2):
            recorder.log({"loss": 1.}, step)
        recorder.finish()
        assert recorder.sdk_process is None
        error = json.loads((output / "run_manifest.json").read_text())["tracking_errors"][0]
        assert error == {"operation": "finish", "type": "TimeoutError"} if reason == "finish" else error == {"operation": "log", "type": "QueueFull"}
        monkeypatch.setattr(tracking(), "SDK_WAIT_SECONDS", 2)


def test_local_persistence_failure_is_not_swallowed_as_tracking_outage(tmp_path):
    def failed_commit():
        raise OSError("fixture disk or volume failure")
    with pytest.raises(OSError, match="disk or volume failure"):
        tracking().Recorder(tmp_path, {"mode": "disabled"}, {"run_id": "identity"}, persist=failed_commit)


def test_recovered_metrics_retain_observed_progress_and_record_rollback(tmp_path):
    manifest = {"run_id": "logical", "last_step": 30, "attempts": [{"attempt_id": "retry"}]}
    recorder = tracking().Recorder(tmp_path, {"mode": "disabled"}, manifest, resumed_step=20)
    recorder.log({"loss": 1.}, 21)
    recorder.finish()
    row = json.loads((tmp_path / "metrics.jsonl").read_text())
    assert row["optimizer_step"] == 21 and row["previous_observed_step"] == 30
    assert row["resumed_from_step"] == 20 and row["rollback_steps"] == 10 and row["attempt_id"] == "retry"
    assert manifest["last_step"] == 30
