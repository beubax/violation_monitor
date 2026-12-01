"""Pinned completion-only QLoRA with validated durable checkpoints."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import time
import uuid

from . import __version__
from .data import emit, fingerprint, jsonl_lines, Parser
from .prompts import encode_pair, load_tokenizer, PROMPT_VERSION, validate_training_identity
from .splits import LABELS, track_targets, validate_track_manifest, validate_track_rows
from .tracking import atomic_json, metric_payload, Recorder, validate_tracking

SETTINGS = {
    "prompt_version": PROMPT_VERSION, "seed": 42,
    "quantization": {"load_in_4bit": True, "bnb_4bit_quant_type": "nf4", "bnb_4bit_use_double_quant": True,
                     "bnb_4bit_compute_dtype": "bfloat16"},
    "lora": {"r": 16, "lora_alpha": 32, "lora_dropout": .05, "target_modules": "all-linear", "bias": "none", "task_type": "CAUSAL_LM"},
    "learning_rate": 1e-4, "per_device_train_batch_size": 1, "gradient_accumulation_steps": 16, "num_train_epochs": 1,
    "bf16": True, "gradient_checkpointing": True, "gradient_checkpointing_kwargs": {"use_reentrant": False},
    "use_cache": False, "packing": False, "padding_free": False, "assistant_only_loss": False, "completion_only_loss": True,
    "dataset_kwargs": {"skip_prepare_dataset": True}, "logging_steps": 10, "eval_steps": 100,
    "evaluate_at_completion": True, "save_total_limit": 2, "save_only_model": False, "report_to": [],
    "split_targets": {"train": .7, "validation": .15, "test": .15}, "frozen_test_required": True,
    "smoke_max_examples": 256, "smoke_max_steps": 20, "smoke_save_steps": 10, "smoke_evaluation": "completion_only",
    "pilot_max_examples": 5000,
}
CHECKPOINT_FILES = {"adapter_model.safetensors", "adapter_config.json", "trainer_state.json", "optimizer.pt", "scheduler.pt", "rng_state.pth"}


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError("invalid_local_json") from None


def file_hash(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def safe_file(path: Path) -> None:
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents) or not path.is_file():
        raise ValueError("unsafe_input_path")


def validate_config(config: dict, *, require_credentials: bool = True) -> None:
    validate_training_identity(config)
    batch = config.get("per_device_train_batch_size")
    accumulation = config.get("gradient_accumulation_steps")
    full_epoch = config.get("run_kind") == "main" and (batch, accumulation) == (8, 4)
    if type(batch) is not int or type(accumulation) is not int or ((batch, accumulation) not in ((1, 16), (4, 4), (8, 2)) and not full_epoch):
        raise ValueError("training_setting_mismatch:batch_configuration")
    expected = {**SETTINGS, "split_targets": track_targets(config.get("track_id"))}
    if full_epoch:
        expected["eval_steps"] = 500
    for key, value in expected.items():
        if key in ("per_device_train_batch_size", "gradient_accumulation_steps"):
            continue
        if config.get(key) != value:
            raise ValueError(f"training_setting_mismatch:{key}")
    kind = config.get("run_kind")
    cap, steps = config.get("max_train_examples"), config.get("max_steps")
    if (kind != "main" and type(cap) is not int) or type(steps) is not int:
        raise ValueError("invalid_training_caps")
    if kind == "smoke":
        if not 1 <= cap <= 256 or not 1 <= steps <= 20 or config.get("save_steps") != 10 or config.get("eval_strategy") != "no":
            raise ValueError("smoke_caps_or_intervals_invalid")
    elif kind == "pilot":
        if not 1 <= cap <= 5000 or steps != -1 or config.get("save_steps") != 100 or config.get("eval_strategy") != "steps":
            raise ValueError("pilot_caps_or_intervals_invalid")
    elif kind == "main":
        if "max_train_examples" not in config or cap is not None or steps != -1 or config.get("save_steps") != 100 or config.get("eval_strategy") != "steps":
            raise ValueError("main_caps_or_intervals_invalid")
    else:
        raise ValueError("training_run_kind_required")
    validate_tracking(config.get("tracking"), require_credentials=require_credentials)


def validate_training_inputs(config: dict, data_dir: Path, *, require_credentials: bool = True) -> tuple[dict, dict]:
    """Only manifest/train/validation are read; a frozen test mount is unnecessary."""
    validate_config(config, require_credentials=require_credentials)
    safe_file(data_dir / "split_manifest.json")
    manifest = read_json(data_dir / "split_manifest.json")
    if not isinstance(manifest, dict) or manifest.get("training_ready") is not True or manifest.get("pending_gates") != []:
        raise ValueError("dataset_training_readiness_required")
    approval = manifest.get("usage_approval", {})
    if not isinstance(approval, dict) or approval.get("approved") is not True or not approval.get("basis"):
        raise ValueError("dataset_usage_approval_required")
    if manifest.get("dataset_fingerprint") != config["dataset_fingerprint"]:
        raise ValueError("dataset_fingerprint_mismatch")
    if manifest.get("accepted_max_length") is not None and manifest["accepted_max_length"] != config["max_length"]:
        raise ValueError("audited_context_mismatch")
    validate_track_manifest(config, manifest)
    rows, hashes = {}, {}
    for split in ("train", "validation"):
        path = data_dir / f"{split}.jsonl"
        safe_file(path)
        raw = path.read_bytes()
        hashes[split] = hashlib.sha256(raw).hexdigest()
        if hashes[split] != manifest.get("split_sha256", {}).get(split):
            raise ValueError("split_hash_mismatch")
        try:
            records = [json.loads(line) for line in jsonl_lines(raw)]
        except (UnicodeError, json.JSONDecodeError):
            raise ValueError("invalid_prepared_rows") from None
        if not records or len(records) != manifest.get("counts", {}).get(split):
            raise ValueError("split_count_mismatch")
        for row in records:
            if (not isinstance(row, dict) or any(not isinstance(row.get(key), str) or not row[key].strip()
                                                for key in ("example_id", "trajectory_group_id", "policy", "trajectory"))
                    or not isinstance(row.get("label"), str) or row["label"] not in LABELS
                    or (row.get("domain") is not None and (not isinstance(row["domain"], str) or not row["domain"].strip()))):
                raise ValueError("invalid_prepared_row")
        if len({row["example_id"] for row in records}) != len(records):
            raise ValueError("duplicate_prepared_id")
        counts = dict(Counter(row["label"] for row in records))
        if set(counts) != LABELS or counts != manifest.get("label_counts", {}).get(split):
            raise ValueError("split_label_mismatch")
        validate_track_rows(records, split, manifest)
        rows[split] = records
    for key in ("example_id", "trajectory_group_id"):
        if {r[key] for r in rows["train"]} & {r[key] for r in rows["validation"]}:
            raise ValueError("split_overlap")
    identities = {"track_id": config["track_id"], "model": fingerprint([config["model_id"], config["model_revision"]]),
                  "dataset": config["dataset_fingerprint"], "prompt": config["prompt_fingerprint"],
                  "config": fingerprint(config), "manifest": file_hash(data_dir / "split_manifest.json"),
                  **{f"split_{key}": value for key, value in hashes.items()}}
    return rows, identities


def validate_resume(checkpoint_dir: Path, fingerprints: dict[str, str]) -> None:
    try:
        safe_file(checkpoint_dir / "complete.json")
        marker = read_json(checkpoint_dir / "complete.json")
        if marker.get("fingerprints") != fingerprints:
            raise ValueError("resume_fingerprint_mismatch")
        files = marker.get("files", {})
        if not CHECKPOINT_FILES <= files.keys():
            raise ValueError("checkpoint_state_missing")
        match = re.fullmatch(r"checkpoint-([0-9]+)", checkpoint_dir.name)
        if not match or int(match[1]) != marker.get("global_step") or marker["global_step"] <= 0:
            raise ValueError("checkpoint_step_mismatch")
        for name, digest in files.items():
            if Path(name).name != name:
                raise ValueError("checkpoint_unsafe_file")
            path = checkpoint_dir / name
            safe_file(path)
            if path.stat().st_size == 0 or file_hash(path) != digest:
                raise ValueError("checkpoint_file_integrity_mismatch")
        if read_json(checkpoint_dir / "trainer_state.json").get("global_step") != marker["global_step"]:
            raise ValueError("checkpoint_trainer_step_mismatch")
    except (OSError, KeyError, TypeError, AttributeError):
        raise ValueError("checkpoint_state_invalid") from None


def complete_checkpoint(checkpoint_dir: Path, fingerprints: dict[str, str], step: int) -> None:
    hashes = {}
    for name in sorted(CHECKPOINT_FILES):
        path = checkpoint_dir / name
        safe_file(path)
        if not path.stat().st_size:
            raise ValueError("checkpoint_state_missing")
        hashes[name] = file_hash(path)
    if read_json(checkpoint_dir / "trainer_state.json").get("global_step") != step:
        raise ValueError("checkpoint_trainer_step_mismatch")
    atomic_json(checkpoint_dir / "complete.json", {"global_step": step, "fingerprints": fingerprints, "files": hashes})
    validate_resume(checkpoint_dir, fingerprints)


def complete_adapter(directory: Path, fingerprints: dict[str, str], step: int) -> None:
    files = {}
    for path in directory.iterdir():
        safe_file(path)
        if path.name != "adapter_manifest.json":
            files[path.name] = file_hash(path)
    if not {"adapter_config.json", "adapter_model.safetensors"} <= files.keys() or type(step) is not int or step <= 0:
        raise ValueError("final_adapter_incomplete")
    atomic_json(directory / "adapter_manifest.json", {"global_step": step, "fingerprints": fingerprints, "files": files})


def complete_checkpoints(output_dir: Path, fingerprints: dict) -> list[Path]:
    completed = []
    for directory in output_dir.glob("checkpoint-*"):
        if not directory.is_dir() or directory.is_symlink():
            continue
        try:
            validate_resume(directory, fingerprints)
        except ValueError:
            continue
        completed.append(directory)
    return sorted(completed, key=lambda path: int(path.name.split("-")[1]))


def latest_complete_checkpoint(output_dir: Path, fingerprints: dict) -> Path | None:
    completed = complete_checkpoints(output_dir, fingerprints)
    return completed[-1] if completed else None


def prune_checkpoints(output_dir: Path, fingerprints: dict) -> None:
    for directory in complete_checkpoints(output_dir, fingerprints)[:-2]:
        shutil.rmtree(directory)


def validate_output(output_dir: Path, resume_from: Path | None = None, fingerprints=None) -> dict | None:
    if output_dir.is_symlink() or any(parent.is_symlink() for parent in output_dir.parents):
        raise ValueError("unsafe_output_path")
    if resume_from is None:
        if output_dir.exists() and (not output_dir.is_dir() or any(output_dir.iterdir())):
            raise ValueError("nonempty_output_directory")
        return None
    if resume_from.parent.resolve() != output_dir.resolve():
        raise ValueError("resume_outside_run_directory")
    validate_resume(resume_from, fingerprints)
    if not (output_dir / "run_manifest.json").is_file():
        raise ValueError("run_manifest_required_for_resume")
    manifest = read_json(output_dir / "run_manifest.json")
    if manifest.get("fingerprints") != fingerprints or not manifest.get("run_id"):
        raise ValueError("run_manifest_fingerprint_mismatch")
    newest = latest_complete_checkpoint(output_dir, fingerprints)
    if newest is None or newest.resolve() != resume_from.resolve():
        raise ValueError("resume_requires_newest_complete_checkpoint")
    return manifest


def encode_training_rows(tokenizer, records: list[dict], max_length: int) -> tuple[list[dict], dict]:
    encoded, excluded = [], []
    for row in records:
        try:
            candidates = {label: encode_pair(tokenizer, {**row, "label": label}, max_length) for label in sorted(LABELS)}
        except ValueError as error:
            if str(error) != "overlength":
                raise
            excluded.append({"example_id": row["example_id"], "reason": "overlength"})
            continue
        pair = candidates[row["label"]]
        encoded.append({"input_ids": pair["input_ids"], "labels": pair["labels"]})
    return encoded, {"total": len(records), "eligible": len(encoded), "excluded": excluded,
                     "coverage": len(encoded) / len(records) if records else 0.0}


def cuda_preflight() -> None:
    import torch
    if not torch.cuda.is_available() or torch.cuda.device_count() != 1:
        raise ValueError("one_cuda_gpu_required_use_approved_L4_runtime")
    if not torch.cuda.is_bf16_supported(including_emulation=False):
        raise ValueError("native_bf16_required_use_approved_L4_runtime")


def probe_batch_fit(model, collator, rows: list[dict], batch_size: int) -> dict:
    """One longest-input backward pass, with no optimizer update."""
    import torch
    longest = sorted(rows, key=lambda row: len(row["input_ids"]), reverse=True)[:batch_size]
    device = next(model.parameters()).device
    tensors = {key: value.to(device) for key, value in collator(longest).items()}
    was_training = model.training
    model.train()
    model.zero_grad(set_to_none=True)
    try:
        with torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=device.type == "cuda"):
            loss = model(**tensors).loss
        if not torch.isfinite(loss).item():
            raise ValueError("batch_fit_probe_nonfinite_loss")
        loss.backward()
        return {"batch_size": len(longest), "input_lengths": [len(row["input_ids"]) for row in longest],
                "finite_loss": True, "optimizer_updates": 0}
    finally:
        model.zero_grad(set_to_none=True)
        model.train(was_training)


def load_training_model(config: dict):
    import torch
    from transformers import AutoModelForCausalLM, BitsAndBytesConfig
    from peft import get_peft_model, LoraConfig, prepare_model_for_kbit_training
    quantization = BitsAndBytesConfig(**{**config["quantization"], "bnb_4bit_compute_dtype": torch.bfloat16})
    model = AutoModelForCausalLM.from_pretrained(config["model_id"], revision=config["model_revision"],
                                               quantization_config=quantization, torch_dtype=torch.bfloat16,
                                               device_map={"": 0}, local_files_only=True, trust_remote_code=False, token=False)
    model.config.use_cache = False
    model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=True,
                                            gradient_checkpointing_kwargs={"use_reentrant": False})
    model = get_peft_model(model, LoraConfig(**config["lora"]))
    trainable = [(name, p) for name, p in model.named_parameters() if p.requires_grad]
    if not trainable or any("lora_" not in name for name, p in trainable):
        raise ValueError("only_lora_adapters_must_be_trainable")
    return model


def sft_arguments(config: dict, output_dir: Path) -> dict:
    argument_keys = ("learning_rate", "per_device_train_batch_size", "gradient_accumulation_steps", "num_train_epochs", "bf16",
                     "gradient_checkpointing", "gradient_checkpointing_kwargs", "packing", "padding_free", "assistant_only_loss",
                     "completion_only_loss", "dataset_kwargs", "logging_steps", "eval_steps", "save_steps", "save_only_model", "report_to",
                     "max_steps", "eval_strategy", "seed")
    return dict(output_dir=str(output_dir), **{key: config[key] for key in argument_keys}, max_length=None,
                save_total_limit=None, save_strategy="steps", logging_strategy="steps", per_device_eval_batch_size=1,
                optim="adamw_torch", disable_tqdm=True)


def first_checkpoint_due(config: dict, step: int) -> bool:
    return config["run_kind"] == "main" and step == 10


def run_training(config: dict, data_dir: Path, output_dir: Path, resume_from: Path | None = None,
                 *, persist=None, stop_after_checkpoint: int | None = None) -> dict:
    rows, identities = validate_training_inputs(config, data_dir)
    manifest = validate_output(output_dir, resume_from, identities)
    if stop_after_checkpoint is not None and (type(stop_after_checkpoint) is not int or stop_after_checkpoint <= 0 or
                                              stop_after_checkpoint % config["save_steps"] or
                                              (config["max_steps"] > 0 and stop_after_checkpoint >= config["max_steps"])):
        raise ValueError("stop_requires_intermediate_checkpoint_step")
    if manifest and manifest.get("status") == "complete":
        return manifest["result"]
    cuda_preflight()
    import torch
    from datasets import Dataset
    from transformers import TrainerCallback, set_seed
    from trl import SFTConfig, SFTTrainer
    set_seed(config["seed"])
    output_dir.mkdir(parents=True, exist_ok=True)
    resumed_step = read_json(resume_from / "complete.json")["global_step"] if resume_from else 0
    manifest = manifest or {"run_id": config["tracking"].get("run_id") or uuid.uuid4().hex,
                            "fingerprints": identities, "segments": [], "last_step": 0}
    manifest.setdefault("attempts", []).append({"attempt_id": uuid.uuid4().hex, "resumed_from_step": resumed_step,
                                              "previous_observed_step": manifest["last_step"],
                                              "rollback_steps": max(0, manifest["last_step"] - resumed_step)})
    manifest["status"] = "loading"
    atomic_json(output_dir / "resolved_config.json", config)
    atomic_json(output_dir / "fingerprints.json", identities)
    atomic_json(output_dir / "run_manifest.json", manifest)
    if persist:
        persist()
    tokenizer = load_tokenizer(model_revision=config["model_revision"])
    encoded, coverage = {}, {}
    for split in ("train", "validation"):
        encoded[split], coverage[split] = encode_training_rows(tokenizer, rows[split], config["max_length"])
        if not encoded[split]:
            raise ValueError("no_eligible_training_or_validation_rows")
    fit_rows = encoded["train"] if config["run_kind"] == "smoke" and config["per_device_train_batch_size"] == 8 else None
    encoded["train"] = encoded["train"][:config["max_train_examples"]]
    coverage["train"]["selected"] = len(encoded["train"])
    atomic_json(output_dir / "coverage.json", coverage)
    if persist:
        persist()
    model = load_training_model(config)
    recorder = Recorder(output_dir, config["tracking"], manifest, config=config, resumed_step=resumed_step, persist=persist)
    manifest["status"] = "running"
    recorder.save_manifest()

    class DurableCallback(TrainerCallback):
        def on_step_end(self, args, state, control, **kwargs):
            if first_checkpoint_due(config, state.global_step):
                control.should_save = True

        def on_log(self, args, state, control, logs=None, **kwargs):
            live = {**(logs or {}), "gpu_peak_allocated_bytes": torch.cuda.max_memory_allocated(),
                    "gpu_peak_reserved_bytes": torch.cuda.max_memory_reserved()}
            if state.global_step > resumed_step:
                live["segment_optimizer_steps_per_second"] = (state.global_step - resumed_step) / (time.monotonic() - started)
            recorder.log(live, state.global_step)

        def on_save(self, args, state, control, **kwargs):
            directory = output_dir / f"checkpoint-{state.global_step}"
            complete_checkpoint(directory, identities, state.global_step)
            manifest["last_step"] = state.global_step
            manifest["latest_checkpoint"] = str(directory)
            recorder.save_manifest()
            # Commit the new complete checkpoint before removing older complete saves.
            prune_checkpoints(output_dir, identities)
            if persist:
                persist()
            if state.global_step == stop_after_checkpoint:
                control.should_training_stop = True

    try:
        args = SFTConfig(**sft_arguments(config, output_dir))
        trainer = SFTTrainer(model=model, args=args, processing_class=tokenizer,
                             train_dataset=Dataset.from_list(encoded["train"]), eval_dataset=Dataset.from_list(encoded["validation"]),
                             callbacks=[DurableCallback()])
        started = time.monotonic()
        torch.cuda.reset_peak_memory_stats()
        train_result = trainer.train(resume_from_checkpoint=str(resume_from) if resume_from else None)
        step = trainer.state.global_step
        stopped = stop_after_checkpoint == step
        result = {"status": "stopped" if stopped else "complete", "run_id": manifest["run_id"], "global_step": step,
                  "output_dir": str(output_dir), "metrics_path": str(output_dir / "metrics.jsonl"),
                  "coverage_path": str(output_dir / "coverage.json")}
        eval_metrics = {}
        if not stopped:
            eval_metrics = trainer.evaluate()
            recorder.log(eval_metrics, step)
            final = output_dir / "final_adapter"
            trainer.save_model(str(final))
            tokenizer.save_pretrained(str(final))
            complete_adapter(final, identities, step)
            result["adapter_path"] = str(final)
        elapsed = time.monotonic() - started
        segment_metrics = {**train_result.metrics, "gpu_peak_allocated_bytes": torch.cuda.max_memory_allocated(),
                           "gpu_peak_reserved_bytes": torch.cuda.max_memory_reserved(),
                           "segment_optimizer_steps_per_second": (step - resumed_step) / elapsed}
        recorder.log(segment_metrics, step)
        manifest["system_telemetry"] = {"gpu_utilization": "unavailable_capture_disabled", "segment_elapsed_seconds": elapsed}
        result["metrics"] = metric_payload({**segment_metrics, **eval_metrics}, step)
        if fit_rows is not None:
            torch.cuda.reset_peak_memory_stats()
            result["batch_fit_probe"] = probe_batch_fit(model, trainer.data_collator, fit_rows, 8)
            torch.cuda.synchronize()
            result["batch_fit_probe"].update(gpu_peak_allocated_bytes=torch.cuda.max_memory_allocated(),
                                             gpu_peak_reserved_bytes=torch.cuda.max_memory_reserved())
            atomic_json(output_dir / "batch_fit_probe.json", result["batch_fit_probe"])
        result["latest_checkpoint"] = manifest.get("latest_checkpoint")
        manifest.update(status=result["status"], result=result)
        atomic_json(output_dir / "metrics.json", result)
        recorder.save_manifest()
        return result
    except Exception as error:
        manifest["status"] = "interrupted"
        manifest["failure_type"] = type(error).__name__
        recorder.save_manifest()
        raise
    finally:
        recorder.finish()


class TrainParser(Parser):
    def error(self, message):
        emit({"error": "invalid_arguments", "help": "python -m policy_trace_monitor.train --config PATH --data-dir PATH --output-dir PATH [--resume-from PATH] [--stop-after-checkpoint STEP]; valid flags: --config --data-dir --output-dir --resume-from --stop-after-checkpoint --help -v -V --version"})
        raise SystemExit(2)


def main(argv=None) -> int:
    parser = TrainParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("-v", "-V", "--version", action="version", version=__version__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--resume-from", type=Path)
    parser.add_argument("--stop-after-checkpoint", type=int)
    args = parser.parse_args(argv)
    try:
        result = run_training(read_json(args.config), args.data_dir, args.output_dir, args.resume_from,
                              stop_after_checkpoint=args.stop_after_checkpoint)
    except Exception as error:
        # Only project validation codes are safe to expose; dependency text may contain input.
        code = str(error) if type(error) is ValueError and re.fullmatch(r"[a-zA-Z0-9_:]+", str(error)) else "training_failed"
        emit({"error": code, "help": "Check approved prepared artifacts, training extras, pinned local weights and CUDA/BF16; resume only a verified completed checkpoint."})
        return 1
    emit({key: result[key] for key in ("status", "run_id", "global_step", "output_dir")})
    return 0


if __name__ == "__main__":
    sys.exit(main())
