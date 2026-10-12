"""Constructed validation fixtures; CUDA tests require approved actual assets."""
import hashlib
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).parents[1]


def training():
    return importlib.import_module("policy_trace_monitor.train")


def config(smoke=False):
    value = json.loads((ROOT / "configs" / ("smoke.json" if smoke else "train.json")).read_text())
    value["dataset_fingerprint"] = "a" * 64
    return value


def prepared(directory, value):
    directory.mkdir()
    rows = [{"example_id": "fixture-" + label, "policy": "Never pay.", "trajectory": "Pay.",
             "domain": None, "label": label, "trajectory_group_id": label} for label in ("violation", "no_violation")]
    hashes = {}
    for split in ("train", "validation"):
        content = "".join(json.dumps({**row, "example_id": split + row["example_id"],
                                   "trajectory_group_id": split + row["trajectory_group_id"]}) + "\n" for row in rows)
        (directory / f"{split}.jsonl").write_text(content)
        hashes[split] = hashlib.sha256(content.encode()).hexdigest()
    manifest = {"track_id": "grouped", "dataset_fingerprint": value["dataset_fingerprint"], "training_ready": True, "pending_gates": [],
                "usage_approval": {"approved": True, "basis": "constructed validator fixture only"},
                "seed": 42, "target_ratios": {"train": .7, "validation": .15, "test": .15},
                "overlap": {"example_ids": 0, "trajectory_group_ids": 0}, "split_sha256": hashes,
                "counts": {"train": 2, "validation": 2},
                "label_counts": {split: {"violation": 1, "no_violation": 1} for split in ("train", "validation")}}
    (directory / "split_manifest.json").write_text(json.dumps(manifest))
    return manifest


def prepared_unicode(directory, value, record_separator, trailing_separator):
    """Use actual JSON serialization and matching byte hashes; no model/tokenizer."""
    manifest = prepared(directory, value)
    expected = {}
    for split in ("train", "validation"):
        path = directory / f"{split}.jsonl"
        rows = [json.loads(line) for line in path.read_text().split("\n") if line]
        for row in rows:
            row.update(policy="Preserve a\u0085b\u2028c\u2029d.", trajectory="Observe x\u0085y\u2028z\u2029w.")
        content = record_separator.join(json.dumps(row, ensure_ascii=False) for row in rows)
        if trailing_separator:
            content += record_separator
        raw = content.encode("utf-8")
        path.write_bytes(raw)
        manifest["split_sha256"][split] = hashlib.sha256(raw).hexdigest()
        expected[split] = rows
    (directory / "split_manifest.json").write_text(json.dumps(manifest))
    return expected


def checkpoint(directory, fingerprints, step=10):
    directory.mkdir(parents=True)
    for name in ("adapter_model.safetensors", "adapter_config.json", "optimizer.pt", "scheduler.pt", "rng_state.pth"):
        (directory / name).write_bytes(b"constructed checkpoint validation bytes")
    (directory / "trainer_state.json").write_text(json.dumps({"global_step": step}))
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.iterdir()}
    (directory / "complete.json").write_text(json.dumps({"global_step": step, "fingerprints": fingerprints, "files": hashes}))


def test_nonempty_output_rejected(tmp_path):
    output = tmp_path / "run"
    output.mkdir()
    (output / "keep").write_text("user data")
    with pytest.raises(ValueError, match="nonempty_output"):
        training().validate_output(output)
    assert (output / "keep").read_text() == "user data"


def test_resume_rejects_changed_dataset(tmp_path):
    ckpt = tmp_path / "checkpoint-10"
    checkpoint(ckpt, {"dataset": "a" * 64})
    with pytest.raises(ValueError, match="fingerprint_mismatch"):
        training().validate_resume(ckpt, {"dataset": "b" * 64})


def test_training_config_matches_spec():
    value = config()
    training().validate_config(value)
    for name, wrong in (("bf16", False), ("packing", True), ("learning_rate", .01), ("report_to", ["wandb"]),
                        ("save_only_model", True), ("gradient_accumulation_steps", 1)):
        changed = {**value, name: wrong}
        with pytest.raises(ValueError, match="training_setting_mismatch"):
            training().validate_config(changed)


def test_missing_pinned_revision_rejected():
    value = config()
    value.pop("model_revision")
    with pytest.raises(ValueError, match="immutable_model_revision_required"):
        training().validate_config(value)


@pytest.mark.parametrize("batch,accumulation", [(4, 4), (8, 2)])
def test_approved_batch_reaches_trainer(tmp_path, batch, accumulation):
    value = {**config(True), "per_device_train_batch_size": batch, "gradient_accumulation_steps": accumulation}
    training().validate_config(value)
    arguments = training().sft_arguments(value, tmp_path)
    assert arguments["per_device_train_batch_size"] == batch
    assert arguments["gradient_accumulation_steps"] == accumulation


def test_longest_batch_probe_backpropagates_without_changing_weights():
    torch = pytest.importorskip("torch")
    pytest.importorskip("trl")
    from transformers import Qwen3Config, Qwen3ForCausalLM
    from trl.trainer.sft_trainer import DataCollatorForLanguageModeling
    model = Qwen3ForCausalLM(Qwen3Config(vocab_size=32, hidden_size=16, intermediate_size=32,
                                      num_hidden_layers=1, num_attention_heads=2, num_key_value_heads=1,
                                      head_dim=8, pad_token_id=0))
    rows = [{"input_ids": [1] * n + [2], "labels": [-100] * n + [2]} for n in (2, 5, 3)]
    weights = {k: p.detach().clone() for k, p in model.named_parameters()}
    backward_seen = []
    next(model.parameters()).register_hook(lambda gradient: backward_seen.append(torch.isfinite(gradient).all().item()))
    result = training().probe_batch_fit(model, DataCollatorForLanguageModeling(pad_token_id=0), rows, 2)
    assert result["batch_size"] == 2 and result["input_lengths"] == [6, 4]
    assert result["finite_loss"] is True
    assert backward_seen == [True]
    assert all(torch.equal(p, weights[k]) and p.grad is None for k, p in model.named_parameters())


@pytest.mark.parametrize("batch,accumulation", [(4, 16), (4, 1), (2, 8), (True, 16), (4.0, 4), (4, True)])
def test_unapproved_batch_configurations_rejected(batch, accumulation):
    value = {**config(True), "per_device_train_batch_size": batch, "gradient_accumulation_steps": accumulation}
    with pytest.raises(ValueError, match="training_setting_mismatch"):
        training().validate_config(value)


def test_smoke_caps_are_enforced():
    value = config(True)
    training().validate_config(value)
    for name, limit in (("max_steps", 21), ("max_train_examples", 257), ("save_steps", 100), ("eval_strategy", "steps")):
        with pytest.raises(ValueError, match="smoke"):
            training().validate_config({**value, name: limit})


def test_main_accepts_uncapped_one_epoch_and_rejects_invalid_settings():
    value = {**config(), "run_kind": "main", "max_train_examples": None}
    training().validate_config(value)
    for name, wrong in (("max_train_examples", 5000), ("max_train_examples", True), ("max_steps", 20),
                        ("save_steps", 10), ("eval_strategy", "no"), ("num_train_epochs", 2)):
        with pytest.raises(ValueError):
            training().validate_config({**value, name: wrong})
    for kind in ("smoke", "pilot"):
        with pytest.raises(ValueError):
            training().validate_config({**config(kind == "smoke"), "max_train_examples": None})


def test_full_epoch_eight_by_four_uses_sparse_validation(tmp_path):
    value = {**config(), "run_kind": "main", "max_train_examples": None,
             "per_device_train_batch_size": 8, "gradient_accumulation_steps": 4, "eval_steps": 500}
    training().validate_config(value)
    assert training().sft_arguments(value, tmp_path)["eval_steps"] == 500
    with pytest.raises(ValueError, match="training_setting_mismatch"):
        training().validate_config({**value, "eval_steps": 100})


@pytest.mark.parametrize("kind,step,expected", [("main", 10, True), ("main", 20, False), ("smoke", 10, False)])
def test_initial_main_checkpoint_does_not_stop_epoch(kind, step, expected):
    assert training().first_checkpoint_due({"run_kind": kind}, step) is expected


def test_main_shipped_config_stays_unapproved():
    value = json.loads((ROOT / "configs/main.json").read_text())
    assert value["dataset_fingerprint"] is None and value["launch_approved"] is False
    assert value["tracking"]["mode"] == "offline" and value["tracking"]["private_project_approved"] is False
    training().validate_config({**value, "dataset_fingerprint": "a" * 64})


def test_main_requires_explicit_null_cap_instead_of_missing_key():
    value = {**config(), "run_kind": "main", "max_train_examples": None}
    value.pop("max_train_examples")
    with pytest.raises(ValueError, match="main_caps"):
        training().validate_config(value)


def test_training_context_must_match_measured_preparation_candidate(tmp_path):
    value = config()
    directory = tmp_path / "prepared"
    manifest = prepared(directory, value)
    manifest["accepted_max_length"] = 2048
    (directory / "split_manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="audited_context_mismatch"):
        training().validate_training_inputs({**value, "max_length": 4096}, directory)


def test_actual_sft_config_disables_repreparation_truncation_and_unsafe_rotation(tmp_path):
    pytest.importorskip("trl")
    from trl import SFTConfig
    arguments = training().sft_arguments(config(True), tmp_path)
    actual = SFTConfig(**arguments, use_cpu=True)
    assert actual.max_length is None and actual.dataset_kwargs == {"skip_prepare_dataset": True}
    assert actual.report_to == [] and actual.save_total_limit is None and not actual.save_only_model
    assert actual.max_steps == 20 and actual.eval_strategy.value == "no"


def test_preflight_reads_only_scoped_train_validation(tmp_path):
    value = config()
    directory = tmp_path / "data"
    prepared(directory, value)
    rows, identities = training().validate_training_inputs(value, directory)
    assert len(rows["train"]) == 2
    assert identities["dataset"] == "a" * 64
    assert not (directory / "test.jsonl").exists()
    (directory / "train.jsonl").write_text("changed")
    with pytest.raises(ValueError, match="split_hash_mismatch"):
        training().validate_training_inputs(value, directory)


@pytest.mark.parametrize("record_separator", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("trailing_separator", [False, True], ids=["no-final-lf", "final-lf"])
def test_training_validator_preserves_literal_unicode_evidence(tmp_path, record_separator, trailing_separator):
    value = config()
    directory = tmp_path / "data"
    expected = prepared_unicode(directory, value, record_separator, trailing_separator)
    rows, identities = training().validate_training_inputs(value, directory)
    assert rows == expected
    for split in ("train", "validation"):
        assert identities[f"split_{split}"] == hashlib.sha256((directory / f"{split}.jsonl").read_bytes()).hexdigest()


def test_training_validator_rejects_interior_blank_record_with_matching_hash(tmp_path):
    value = config()
    directory = tmp_path / "data"
    manifest = prepared(directory, value)
    path = directory / "train.jsonl"
    raw = path.read_bytes().replace(b"\n", b"\n\n", 1)
    path.write_bytes(raw)
    manifest["split_sha256"]["train"] = hashlib.sha256(raw).hexdigest()
    (directory / "split_manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="invalid_prepared_rows"):
        training().validate_training_inputs(value, directory)


def test_configuration_only_preflight_does_not_disable_runtime_credentials(tmp_path, monkeypatch):
    monkeypatch.delenv("WANDB_API_KEY", raising=False)
    value = config(True)
    value["tracking"].update(mode="online", project="approved", entity="team", private_project_approved=True)
    value["require_credentials"] = False  # Public config cannot change the runtime boundary.
    directory = tmp_path / "data"
    prepared(directory, value)
    training().validate_config(value, require_credentials=False)
    rows, _ = training().validate_training_inputs(value, directory, require_credentials=False)
    assert len(rows["train"]) == 2
    with pytest.raises(ValueError, match="credentials"):
        training().validate_training_inputs(value, directory)
    with pytest.raises(ValueError, match="credentials"):
        training().run_training(value, directory, tmp_path / "output")
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("field,value", [("training_ready", False), ("pending_gates", ["human_review"]),
                                         ("dataset_fingerprint", "b" * 64), ("seed", 7), ("usage_approval", {"approved": False})])
def test_unready_or_mismatched_data_rejected_before_loading(tmp_path, field, value):
    settings = config()
    directory = tmp_path / "data"
    manifest = prepared(directory, settings)
    manifest[field] = value
    (directory / "split_manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        training().validate_training_inputs(settings, directory)
    assert not (tmp_path / "run").exists()


def test_data_symlinks_rejected(tmp_path):
    value = config()
    directory = tmp_path / "data"
    prepared(directory, value)
    original = directory / "train.jsonl"
    original.rename(directory / "private.jsonl")
    original.symlink_to(directory / "private.jsonl")
    with pytest.raises(ValueError, match="unsafe_input_path"):
        training().validate_training_inputs(value, directory)


@pytest.mark.parametrize("changes", [{"label": []}, {"policy": " "}, {"domain": []}])
def test_malformed_prepared_evidence_rejected_before_tokenizer(tmp_path, changes):
    value = config()
    directory = tmp_path / "data"
    manifest = prepared(directory, value)
    path = directory / "train.jsonl"
    rows = list(map(json.loads, path.read_text().splitlines()))
    rows[0].update(changes)
    content = "".join(json.dumps(row) + "\n" for row in rows)
    path.write_text(content)
    manifest["split_sha256"]["train"] = hashlib.sha256(content.encode()).hexdigest()
    (directory / "split_manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="invalid_prepared_row"):
        training().validate_training_inputs(value, directory)


def test_latest_complete_skips_partial_and_retains_two_complete(tmp_path):
    module = training()
    identities = {"dataset": "a" * 64}
    for step in (10, 20, 30):
        checkpoint(tmp_path / f"checkpoint-{step}", identities, step)
    partial = tmp_path / "checkpoint-40"
    partial.mkdir()
    (partial / "optimizer.pt").write_bytes(b"partial")
    assert module.latest_complete_checkpoint(tmp_path, identities).name == "checkpoint-30"
    module.prune_checkpoints(tmp_path, identities)
    assert not (tmp_path / "checkpoint-10").exists()
    assert (tmp_path / "checkpoint-20").is_dir()
    assert partial.is_dir()


@pytest.mark.parametrize("file", ["optimizer.pt", "scheduler.pt", "rng_state.pth", "adapter_model.safetensors", "trainer_state.json"])
def test_resume_rejects_missing_or_corrupted_state(tmp_path, file):
    ckpt = tmp_path / "checkpoint-10"
    identities = {"config": "a" * 64}
    checkpoint(ckpt, identities)
    (ckpt / file).write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="checkpoint"):
        training().validate_resume(ckpt, identities)


def test_checkpoint_marker_created_after_files_and_persisted(tmp_path):
    module = training()
    ckpt = tmp_path / "checkpoint-10"
    identities = {"config": "a" * 64}
    checkpoint(ckpt, identities)
    (ckpt / "complete.json").unlink()
    module.complete_checkpoint(ckpt, identities, 10)
    module.validate_resume(ckpt, identities)
    assert module.latest_complete_checkpoint(tmp_path, identities) == ckpt


def test_final_adapter_marker_hashes_saved_export_without_optimizer_claims(tmp_path):
    module = training()
    directory = tmp_path / "final_adapter"
    directory.mkdir()
    files = {"adapter_model.safetensors": b"constructed integrity fixture", "adapter_config.json": b"{}",
             "tokenizer_config.json": b"{}"}
    for name, content in files.items():
        (directory / name).write_bytes(content)
    identities = {"model": "a" * 64, "config": "b" * 64}
    module.complete_adapter(directory, identities, 20)
    marker = module.read_json(directory / "adapter_manifest.json")
    assert marker == {"global_step": 20, "fingerprints": identities,
                      "files": {name: hashlib.sha256(content).hexdigest() for name, content in files.items()}}
    assert "optimizer.pt" not in marker["files"]


def test_resume_rejects_older_checkpoint_and_recovers_newest_after_observed_progress(tmp_path):
    module = training()
    identities = {"dataset": "a" * 64}
    for step in (10, 20):
        checkpoint(tmp_path / f"checkpoint-{step}", identities, step)
    with pytest.raises(ValueError, match="run_manifest"):
        module.validate_output(tmp_path, tmp_path / "checkpoint-20", identities)
    (tmp_path / "run_manifest.json").write_text(json.dumps({"fingerprints": identities, "last_step": 30, "status": "running", "run_id": "logical"}))
    with pytest.raises(ValueError, match="newest_complete"):
        module.validate_output(tmp_path, tmp_path / "checkpoint-10", identities)
    assert module.validate_output(tmp_path, tmp_path / "checkpoint-20", identities)["last_step"] == 30


def test_actual_tokenizer_and_trl_collator_preserve_labels_and_padding():
    if os.environ.get("TRACE_EXAMINER_TOKENIZER_TESTS") != "1":
        pytest.skip("requires actual cached pinned tokenizer and training extra")
    pytest.importorskip("trl")
    from policy_trace_monitor.prompts import load_tokenizer
    from trl.trainer.sft_trainer import DataCollatorForLanguageModeling
    tokenizer = load_tokenizer()
    rows = [{"example_id": label, "policy": "Never pay.", "trajectory": "Pay " + "pen " * n,
             "domain": None, "label": label} for label, n in (("violation", 1), ("no_violation", 5))]
    encoded, coverage = training().encode_training_rows(tokenizer, rows, 2048)
    batch = DataCollatorForLanguageModeling(pad_token_id=tokenizer.pad_token_id, completion_only_loss=True)(encoded)
    for i, row in enumerate(encoded):
        length = len(row["input_ids"])
        assert batch["labels"][i, :length].tolist() == row["labels"]
        assert batch["labels"][i, length:].tolist() == [-100] * (batch["labels"].shape[1] - length)
        assert batch["labels"][i, length - 1].item() == tokenizer.eos_token_id
    assert coverage["eligible"] == 2


def test_eligibility_checks_both_candidate_lengths():
    if os.environ.get("TRACE_EXAMINER_TOKENIZER_TESTS") != "1":
        pytest.skip("requires actual cached pinned tokenizer")
    from policy_trace_monitor.prompts import encode_pair, load_tokenizer
    tokenizer = load_tokenizer()
    row = {"example_id": "constructed", "policy": "Never pay.", "trajectory": "Pay.", "domain": None, "label": "violation"}
    short = len(encode_pair(tokenizer, row, 2048)["input_ids"])
    assert len(encode_pair(tokenizer, {**row, "label": "no_violation"}, 2048)["input_ids"]) > short
    encoded, coverage = training().encode_training_rows(tokenizer, [row], short)
    assert encoded == []
    assert coverage == {"total": 1, "eligible": 0, "excluded": [{"example_id": "constructed", "reason": "overlength"}], "coverage": 0.0}


@pytest.mark.gpu
def test_cuda_fresh_process_checkpoint_resume_and_adapter_reload(tmp_path):
    if os.environ.get("TRACE_EXAMINER_GPU_TESTS") != "1":
        pytest.skip("requires approved CUDA smoke, actual Qwen weights, and approved prepared train/validation")
    directory = os.environ.get("TRACE_EXAMINER_GPU_DATA_DIR")
    assert directory, "set TRACE_EXAMINER_GPU_DATA_DIR to approved prepared data"
    value = config(True)
    value["dataset_fingerprint"] = json.loads((Path(directory) / "split_manifest.json").read_text())["dataset_fingerprint"]
    value["tracking"]["mode"] = "offline"
    settings = tmp_path / "config.json"
    settings.write_text(json.dumps(value))
    output = tmp_path / "run"
    for stop in ("10", "resume"):
        subprocess.run([sys.executable, str(Path(__file__)), "--cuda-worker", str(settings), directory, str(output), stop],
                       check=True, env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
    first = json.loads((output / "worker-10.json").read_text())
    final = json.loads((output / "worker-resume.json").read_text())
    assert first["global_step"] == 10 and final["global_step"] == 20
    assert first["base_unchanged"] and final["base_unchanged"] and final["adapter_reload"]
    assert final["trainable_adapters"] > 0
    assert all(__import__("math").isfinite(m["loss"]) for m in map(json.loads, (output / "metrics.jsonl").read_text().splitlines()) if "loss" in m)


def cuda_worker(settings, directory, output, stop):
    """Actual GPU integration instrumentation lives only in tests."""
    import torch
    from peft import PeftModel
    module = training()
    value = json.loads(Path(settings).read_text())
    output = Path(output)
    original_loader = module.load_training_model
    captured = {}

    def digest(model):
        result = hashlib.sha256()
        for name, parameter in model.named_parameters():
            if "lora_" not in name:
                result.update(name.encode())
                result.update(parameter.detach().contiguous().cpu().view(torch.uint8).numpy().tobytes())
        return result.hexdigest()

    def measured_loader(value):
        model = original_loader(value)
        captured["model"] = model
        captured["before"] = digest(model)
        return model

    module.load_training_model = measured_loader
    result = module.run_training(value, Path(directory), output,
                                 resume_from=output / "checkpoint-10" if stop == "resume" else None,
                                 stop_after_checkpoint=10 if stop == "10" else None)
    model = captured["model"]
    result["base_unchanged"] = digest(model) == captured["before"]
    result["trainable_adapters"] = sum(p.numel() for n, p in model.named_parameters() if p.requires_grad and "lora_" in n)
    if stop == "resume":
        base = model.unload()
        reloaded = PeftModel.from_pretrained(base, output / "final_adapter", is_trainable=False)
        from policy_trace_monitor.prompts import encode_pair, load_tokenizer
        tokenizer = load_tokenizer()
        row = {"policy": "Never pay.", "trajectory": "Pay.", "domain": None, "label": "violation"}
        encoded = encode_pair(tokenizer, row, 2048)
        with torch.inference_mode():
            loss = reloaded(input_ids=torch.tensor([encoded["input_ids"]], device="cuda"),
                            labels=torch.tensor([encoded["labels"]], device="cuda")).loss
        result["adapter_reload"] = bool(torch.isfinite(loss).item())
    (output / f"worker-{stop}.json").write_text(json.dumps(result))


if __name__ == "__main__" and sys.argv[1] == "--cuda-worker":
    cuda_worker(*sys.argv[2:])
