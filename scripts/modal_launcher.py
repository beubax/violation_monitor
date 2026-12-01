"""Local validation and explicitly approved, detached Modal batch execution."""
import argparse
import copy
from datetime import date
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

from policy_trace_monitor import __version__
from policy_trace_monitor.data import emit
from policy_trace_monitor.tracking import atomic_json
from policy_trace_monitor.train import (file_hash, latest_complete_checkpoint, read_json, safe_file,
    validate_output, validate_training_inputs)

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "pytorch/pytorch@sha256:417bd75df6365104c283ea4c1651fb3530d9eb5a4c2fafa51943cff2a94e6385"
APPROVALS = ("launch_approved", "resources_approved", "data_approved", "model_download_approved",
             "single_writer_confirmed", "budget_approved")
SOURCE_FILES = {"__init__.py", "data.py", "readiness.py", "splits.py", "prompts.py", "scoring.py", "tracking.py", "train.py", "evaluate.py"}


def safe_subdir(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", value):
        raise ValueError("unsafe_subdirectory")
    return value


def safe_output(path: Path) -> None:
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
        raise ValueError("unsafe_output_path")


def mounted_path(mount: Path, subdir: str) -> Path:
    # Modal's trusted mount is a symlink; never resolve caller-controlled descendants.
    path = mount.resolve(strict=True) / safe_subdir(subdir)
    safe_output(path)
    return path


def validate_launch(config: dict) -> dict:
    """Operator attestations are local checks, never claims of account verification."""
    if not isinstance(config, dict) or any(config.get(key) is not True for key in APPROVALS):
        raise ValueError("explicit_launch_resource_data_budget_approvals_required")
    fixed = {"image": IMAGE, "python": "3.12", "gpu": "L4", "gpu_count": 1, "retries": 0}
    if any(config.get(key) != value or (isinstance(value, int) and type(config.get(key)) is not int)
           for key, value in fixed.items()):
        raise ValueError("pinned_runtime_required")
    full_epoch = config.get("full_epoch_approved") is True
    evaluation = config.get("evaluation_approved") is True
    if full_epoch and evaluation:
        raise ValueError("conflicting_extended_runtime_approvals")
    timeout_limit = 28800 if full_epoch else (3600 if evaluation else 1800)
    for key, maximum in (("timeout", timeout_limit), ("startup_timeout", 600), ("max_starts", 1 if full_epoch or evaluation else 3)):
        if type(config.get(key)) is not int or not 1 <= config[key] <= maximum:
            raise ValueError("bounded_timeout_start_budget_required")
    for key in ("account", "profile", "environment", "data_volume", "checkpoint_volume"):
        if not isinstance(config.get(key), str) or not re.fullmatch(r"[A-Za-z0-9_-]+", config[key]):
            raise ValueError("resolved_account_resources_required")
    if config["data_volume"] == config["checkpoint_volume"]:
        raise ValueError("separate_data_checkpoint_volumes_required")
    if config.get("wandb_secret") is not None and (not isinstance(config["wandb_secret"], str)
            or not re.fullmatch(r"[A-Za-z0-9_-]+", config["wandb_secret"])):
        raise ValueError("invalid_secret_name")
    if type(config.get("cpu")) not in (int, float) or not 0 < config["cpu"] <= 2 or type(config.get("memory_mb")) is not int or not 1 <= config["memory_mb"] <= 8192:
        raise ValueError("bounded_cpu_memory_required")
    if not isinstance(config.get("purpose"), str) or not config["purpose"].strip():
        raise ValueError("launch_purpose_required")
    for key in ("gpu_rate_usd_per_hour", "other_cost_allowance_usd", "remaining_envelope_usd"):
        number = config.get(key)
        if type(number) not in (int, float) or not math.isfinite(number) or number < 0:
            raise ValueError("resolved_rates_envelope_required")
    if config["gpu_rate_usd_per_hour"] <= 0 or config["other_cost_allowance_usd"] <= 0:
        raise ValueError("startup_cpu_memory_other_cost_allowance_required")
    if full_epoch and (config["other_cost_allowance_usd"] < 2 or config["remaining_envelope_usd"] > 10):
        raise ValueError("full_epoch_cost_allowance_required")
    if evaluation and (config["other_cost_allowance_usd"] < .5 or config["remaining_envelope_usd"] > 10):
        raise ValueError("evaluation_cost_allowance_required")
    try:
        checked = date.fromisoformat(config["rates_checked_at"])
    except (KeyError, ValueError, TypeError):
        raise ValueError("current_rates_required") from None
    if checked != date.today():
        raise ValueError("current_rates_required")
    # Startup is separately timed and may allocate a GPU; include it per start.
    gpu_estimate = config["gpu_rate_usd_per_hour"] * config["max_starts"] * (config["timeout"] + config["startup_timeout"]) / 3600
    total = gpu_estimate + config["other_cost_allowance_usd"]
    if total > config["remaining_envelope_usd"] or config["remaining_envelope_usd"] > 20:
        raise ValueError("launch_exceeds_remaining_envelope")
    return {**config, "gpu_estimate_usd": round(gpu_estimate, 4), "potential_charge_usd": round(total, 4)}


def stage_bundle(project_dir: Path, output_dir: Path) -> dict:
    safe_output(project_dir)
    safe_output(output_dir)
    if output_dir.resolve().is_relative_to(project_dir.resolve()) or project_dir.resolve().is_relative_to(output_dir.resolve()):
        raise ValueError("unsafe_bundle_overlap")
    if output_dir.exists() and (not output_dir.is_dir() or any(output_dir.iterdir())):
        raise ValueError("nonempty_bundle_output")
    names = [Path(name) for name in ("pyproject.toml", "uv.lock", "configs/train.json", "configs/smoke.json", "scripts/modal_launcher.py")]
    for name in ("configs/evaluate.json", "configs/main.json"):
        if (project_dir / name).exists():
            names.append(Path(name))
    source = project_dir / "src/policy_trace_monitor"
    safe_output(source)
    if not source.is_dir():
        raise ValueError("source_directory_required")
    # Only package Python files are code; data/assets/configs cannot hitch a ride.
    for path in source.rglob("*"):
        if path.is_symlink():
            raise ValueError("unsafe_bundle_symlink")
        relative = path.relative_to(project_dir)
        if path.is_file() and path.parent == source and path.name in SOURCE_FILES:
            names.append(relative)
    for relative in names:
        safe_file(project_dir / relative)
    output_dir.mkdir(parents=True, exist_ok=True)
    for relative in names:
        destination = output_dir / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(project_dir / relative, destination)
    return {"status": "staged", "files": len(names), "output_dir": str(output_dir)}


def training_upload_files(config: dict, data_dir: Path, approved: bool, *, require_credentials: bool = True) -> list[Path]:
    if approved is not True:
        raise ValueError("separate_data_upload_approval_required")
    validate_training_inputs(config, data_dir, require_credentials=require_credentials)
    return [data_dir / name for name in ("train.jsonl", "validation.jsonl", "split_manifest.json")]


def checkpoint_path(root: Path, relative: str | None) -> Path | None:
    if relative is None:
        return None
    if not isinstance(relative, str) or not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*(?:\.[A-Za-z0-9_-]+)?", relative):
        raise ValueError("unsafe_checkpoint_relative_path")
    path = root / relative
    safe_output(path)
    return path


def evaluation_upload_files(config: dict, data_dir: Path, split: str, approved: bool, adapter=None,
                            calibration=None, *, require_credentials=True) -> list[Path]:
    if approved is not True:
        raise ValueError("separate_evaluation_input_approval_required")
    from policy_trace_monitor.evaluate import validate_evaluation_inputs
    validate_evaluation_inputs(config, data_dir, split, adapter, calibration, require_credentials=require_credentials)
    return [data_dir / f"{split}.jsonl", data_dir / "split_manifest.json"]


def prepare_evaluation_attempt(config: dict, data_dir: Path, split: str, output_dir: Path, control: Path,
                               max_starts: int, persist, adapter=None, calibration=None) -> dict:
    from policy_trace_monitor.evaluate import validate_evaluation_inputs
    _, identities, _, _ = validate_evaluation_inputs(config, data_dir, split, adapter, calibration)
    safe_output(output_dir)
    safe_output(control)
    if output_dir.exists() and any(path.is_symlink() for path in output_dir.rglob("*")):
        raise ValueError("unsafe_run_symlink")
    run_id = config["tracking"].get("run_id")
    safe_subdir(run_id)
    if "/" in run_id or control.resolve().is_relative_to(output_dir.resolve()):
        raise ValueError("unsafe_run_control_path")
    if type(max_starts) is not int or not 1 <= max_starts <= 3:
        raise ValueError("invalid_start_budget")
    if (output_dir / "run_manifest.json").exists():
        safe_file(output_dir / "run_manifest.json")
        manifest = read_json(output_dir / "run_manifest.json")
        if manifest.get("fingerprints") != identities or manifest.get("run_id") != run_id:
            raise ValueError("run_manifest_fingerprint_mismatch")
        if manifest.get("status") == "complete":
            files = manifest.get("files", {})
            expected = {"report.json", "predictions.json", "calibration.json", "coverage.json", "resolved_config.json"}
            if not isinstance(files, dict) or set(files) != expected:
                raise ValueError("evaluation_result_integrity_required")
            for name, digest in files.items():
                safe_file(output_dir / name)
                if file_hash(output_dir / name) != digest:
                    raise ValueError("evaluation_result_integrity_mismatch")
            result = manifest.get("result", {})
            if (not isinstance(result, dict) or result.get("status") != "complete" or result.get("run_id") != run_id
                    or result.get("output_dir") != str(output_dir)
                    or any(result.get(key) != str(output_dir / filename) for key, filename in
                           (("report_path", "report.json"), ("predictions_path", "predictions.json"), ("calibration_path", "calibration.json")))):
                raise ValueError("completed_result_invalid")
            return {"result": result}
    # No resumable evaluation state is claimed; preserve partial private artifacts.
    validate_output(output_dir)
    ledger = {"run_id": run_id, "fingerprints": identities, "starts": 0}
    if control.exists():
        safe_file(control)
        ledger = read_json(control)
        if ledger.get("run_id") != run_id or ledger.get("fingerprints") != identities:
            raise ValueError("start_ledger_fingerprint_mismatch")
    if type(ledger.get("starts")) is not int or not 0 <= ledger["starts"] < max_starts:
        raise ValueError("start_budget_exhausted")
    ledger["starts"] += 1
    control.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(control, ledger)
    persist()
    return {"starts": ledger["starts"]}


def prepare_training_attempt(config: dict, data_dir: Path, output_dir: Path, control: Path,
                             max_starts: int, persist) -> dict:
    _, fingerprints = validate_training_inputs(config, data_dir)
    safe_output(output_dir)
    safe_output(control)
    if output_dir.exists() and any(path.is_symlink() for path in output_dir.rglob("*")):
        raise ValueError("unsafe_run_symlink")
    if type(max_starts) is not int or not 1 <= max_starts <= 3:
        raise ValueError("invalid_start_budget")
    run_id = config["tracking"].get("run_id")
    safe_subdir(run_id)
    if "/" in run_id or control.resolve().is_relative_to(output_dir.resolve()):
        raise ValueError("unsafe_run_control_path")
    manifest = None
    if (output_dir / "run_manifest.json").exists():
        safe_file(output_dir / "run_manifest.json")
        manifest = read_json(output_dir / "run_manifest.json")
        if manifest.get("fingerprints") != fingerprints or manifest.get("run_id") != run_id:
            raise ValueError("run_manifest_fingerprint_mismatch")
        if manifest.get("status") == "complete":
            result = manifest.get("result")
            if not isinstance(result, dict) or result.get("run_id") != run_id or result.get("status") != "complete":
                raise ValueError("completed_result_invalid")
            return {"result": result}
    resume = latest_complete_checkpoint(output_dir, fingerprints)
    if output_dir.exists() and any(output_dir.iterdir()) and resume is None:
        raise ValueError("nonempty_run_requires_verified_checkpoint")
    validate_output(output_dir, resume, fingerprints)
    ledger = {"run_id": run_id, "fingerprints": fingerprints, "starts": 0}
    if control.exists():
        safe_file(control)
        ledger = read_json(control)
        if ledger.get("run_id") != run_id or ledger.get("fingerprints") != fingerprints:
            raise ValueError("start_ledger_fingerprint_mismatch")
    elif manifest is not None:
        raise ValueError("existing_run_requires_start_ledger")
    if type(ledger.get("starts")) is not int or not 0 <= ledger["starts"] < max_starts:
        raise ValueError("start_budget_exhausted")
    ledger["starts"] += 1
    control.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(control, ledger)
    persist()
    return {"resume_from": resume, "starts": ledger["starts"]}


def download_public_model(config: dict, cache: Path, persist) -> None:
    """Only an approved remote invocation reaches this bounded public download."""
    from huggingface_hub import snapshot_download
    snapshot_download(repo_id=config["model_id"], revision=config["model_revision"], token=False,
                      cache_dir=str(cache), max_workers=2,
                      allow_patterns=["config.json", "generation_config.json", "*.safetensors", "*.safetensors.index.json",
                                      "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json", "vocab.json", "merges.txt"])
    persist()


def remote_runtime_preflight() -> dict:
    from policy_trace_monitor.train import cuda_preflight
    cuda_preflight()
    if sys.version_info[:2] != (3, 12):
        raise ValueError("python_312_required")
    pins = {"torch": "2.8.0", "transformers": "4.56.2", "trl": "0.23.1", "peft": "0.17.1",
            "accelerate": "1.10.1", "datasets": "4.1.1", "huggingface-hub": "0.35.3",
            "tokenizers": "0.22.1", "bitsandbytes": "0.47.0", "wandb": "0.22.1", "modal": "1.6.1"}
    installed = {package: version(package) for package in pins}
    if any(installed[package].split("+")[0] != expected for package, expected in pins.items()):
        raise ValueError("runtime_dependency_version_mismatch")
    import torch
    return {"python": sys.version.split()[0], "dependencies": installed, "cuda": torch.version.cuda,
            "gpu": torch.cuda.get_device_name(0), "native_bf16": True, "model_loading": "pending_training_backend"}


def remote_job(mode: str, config: dict, launch: dict, data_subdir: str, run_id: str,
               checkpoint_volume, stop_after_checkpoint=None, split=None, adapter=None, calibration=None) -> dict:
    """Called in a GPU container only; Volume reload precedes all restart reads."""
    try:
        checkpoint_volume.reload()
        data_dir = mounted_path(Path("/data"), data_subdir)
        output_dir = mounted_path(Path("/checkpoints"), f"runs/{safe_subdir(run_id)}")
        control = mounted_path(Path("/checkpoints"), "control") / f"{safe_subdir(run_id)}.json"
        if mode == "train":
            attempt = prepare_training_attempt(config, data_dir, output_dir, control, launch["max_starts"], checkpoint_volume.commit)
            if "result" in attempt:
                return attempt["result"]
        elif mode == "evaluate":
            if stop_after_checkpoint is not None:
                raise ValueError("evaluation_cannot_stop_training_checkpoint")
            adapter = checkpoint_path(Path("/checkpoints").resolve(strict=True), adapter)
            calibration = checkpoint_path(Path("/checkpoints").resolve(strict=True), calibration)
            attempt = prepare_evaluation_attempt(config, data_dir, split, output_dir, control, launch["max_starts"],
                                                 checkpoint_volume.commit, adapter, calibration)
            if "result" in attempt:
                return attempt["result"]
        else:
            raise ValueError("invalid_job_mode")
        from policy_trace_monitor.train import run_training
        runtime = remote_runtime_preflight()
        atomic_json(control.parent / f"{run_id}-runtime-{attempt['starts']}.json", runtime)
        checkpoint_volume.commit()
        download_public_model(config, mounted_path(Path("/checkpoints"), "hf-cache"), checkpoint_volume.commit)
        if mode == "train":
            result = run_training(config, data_dir, output_dir, attempt["resume_from"], persist=checkpoint_volume.commit,
                                  stop_after_checkpoint=stop_after_checkpoint)
        else:
            from policy_trace_monitor.evaluate import run_evaluation
            result = run_evaluation(config, data_dir, split, output_dir, adapter, calibration, persist=checkpoint_volume.commit)
        runtime["model_loading"] = "verified_by_actual_" + ("training" if mode == "train" else "evaluation") + "_backend"
        atomic_json(control.parent / f"{run_id}-runtime-{attempt['starts']}.json", runtime)
        checkpoint_volume.commit()
        return result
    except Exception as error:
        code = str(error) if type(error) is ValueError and re.fullmatch(r"[a-zA-Z0-9_:]+", str(error)) else "remote_job_failed"
        raise RuntimeError(code) from None


def create_app(launch: dict, bundle: Path):
    """Lazy definitions only: no build, lookup or submission until App.run()."""
    validate_launch(launch)
    os.environ["MODAL_PROFILE"] = launch["profile"]
    import modal
    from modal.config import _set_profile
    _set_profile(launch["profile"])
    image = (modal.Image.from_registry(launch["image"], add_python="3.12")
             .pip_install("uv==0.8.14")
             .add_local_dir(bundle, "/opt/job", copy=True)
             .run_commands("cd /opt/job && uv sync --frozen --no-dev --python /usr/local/bin/python3.12 --extra training --extra cuda --extra scoring --extra cloud")
             .env({"PATH": "/opt/job/.venv/bin:/usr/local/bin:/usr/bin:/bin", "PYTHONPATH": "/opt/job/src:/opt/job",
                   "HF_HOME": "/checkpoints/hf-home", "HF_HUB_CACHE": "/checkpoints/hf-cache",
                   "HF_HUB_DOWNLOAD_TIMEOUT": "60", "HF_HUB_ETAG_TIMEOUT": "30", "HF_HUB_DISABLE_TELEMETRY": "1"}))
    volumes = {mount: modal.Volume.from_name(launch[key], environment_name=launch["environment"], create_if_missing=False)
               for mount, key in (("/data", "data_volume"), ("/checkpoints", "checkpoint_volume"))}
    secrets = ([modal.Secret.from_name(launch["wandb_secret"], environment_name=launch["environment"], required_keys=["WANDB_API_KEY"])]
               if launch["wandb_secret"] else [])
    app = modal.App("trace-examiner")

    bounded_resources = launch.get("full_epoch_approved") is True or launch.get("evaluation_approved") is True
    cpu = (launch["cpu"], launch["cpu"]) if bounded_resources else launch["cpu"]
    memory = (launch["memory_mb"], launch["memory_mb"]) if bounded_resources else launch["memory_mb"]
    @app.function(image=image, gpu=launch["gpu"], cpu=cpu, memory=memory,
                  timeout=launch["timeout"], startup_timeout=launch["startup_timeout"], retries=0,
                  volumes=volumes, secrets=secrets, max_containers=1, serialized=True, include_source=False)
    def job(mode, config, launch, data_subdir, run_id, stop_after_checkpoint=None, split=None, adapter=None, calibration=None):
        from scripts.modal_launcher import remote_job
        return remote_job(mode, config, launch, data_subdir, run_id, volumes["/checkpoints"], stop_after_checkpoint, split, adapter, calibration)

    return app, job, volumes


class LaunchParser(argparse.ArgumentParser):
    def error(self, message):
        flags = " ".join(flag for action in self._actions for flag in action.option_strings)
        emit({"error": "invalid_arguments", "help": f"{self.prog}: valid flags: {flags}; commands: preflight bundle upload launch result"})
        raise SystemExit(2)


def main(argv=None) -> int:
    parser = LaunchParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("-v", "-V", "--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", parser_class=LaunchParser)
    stage = commands.add_parser("bundle", help="Stage only allowlisted code/config/lock locally", allow_abbrev=False)
    stage.add_argument("--project-dir", type=Path, default=ROOT)
    stage.add_argument("--output-dir", type=Path, required=True)
    for command in ("preflight", "upload", "launch"):
        child = commands.add_parser(command, help="Local checks" if command == "preflight" else "Explicitly approved cloud operation", allow_abbrev=False)
        child.add_argument("--launch-config", type=Path, required=True)
        child.add_argument("--config-path", type=Path, required=True)
        child.add_argument("--data-dir", type=Path, required=True)
        child.add_argument("--data-subdir", required=True)
        child.add_argument("--run-id", required=True)
        child.add_argument("--launch-approved", action="store_true")
        child.add_argument("--mode", choices=["train", "evaluate"], default="train")
        child.add_argument("--split", choices=["validation", "test"])
        child.add_argument("--evaluation-input-approved", action="store_true")
        child.add_argument("--checkpoint-dir", type=Path, help="Local mirror of checkpoint Volume for evaluation validation")
        child.add_argument("--adapter", help="Checkpoint-Volume-relative adapter directory")
        child.add_argument("--calibration", help="Checkpoint-Volume-relative frozen calibration file")
        if command == "upload":
            child.add_argument("--data-upload-approved", action="store_true")
        if command == "launch":
            child.add_argument("--stop-after-checkpoint", type=int)
            child.add_argument("--receipt", type=Path, required=True)
    result = commands.add_parser("result", help="Read one saved detached call; no launch", allow_abbrev=False)
    result.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command is None:
        emit({"bin": str(Path(__file__).resolve()), "status": "local_only_no_launch", "help": "python scripts/modal_launcher.py --help"})
        return 0
    try:
        if args.command == "bundle":
            emit(stage_bundle(args.project_dir, args.output_dir))
            return 0
        if args.command == "result":
            safe_file(args.receipt)
            receipt = read_json(args.receipt)
            os.environ["MODAL_PROFILE"] = receipt["profile"]
            import modal
            from modal.config import _set_profile
            _set_profile(receipt["profile"])
            try:
                result = modal.FunctionCall.from_id(receipt["call_id"]).get(timeout=0)
            except (modal.exception.TimeoutError, TimeoutError):
                emit({"status": "pending", "app_id": receipt["app_id"], "call_id": receipt["call_id"]})
                return 0
            emit({key: result[key] for key in ("status", "run_id", "global_step") if key in result})
            return 0
        launch = read_json(args.launch_config)
        launch["launch_approved"] = args.launch_approved
        launch = validate_launch(launch)
        safe_subdir(args.data_subdir)
        safe_subdir(args.run_id)
        if "/" in args.run_id:
            raise ValueError("unsafe_run_id")
        safe_file(args.config_path)
        config = copy.deepcopy(read_json(args.config_path))
        config["tracking"]["run_id"] = args.run_id
        if launch.get("full_epoch_approved") is True and (args.mode != "train" or config.get("run_kind") != "main"):
            raise ValueError("full_epoch_requires_main_training")
        if launch.get("evaluation_approved") is True and args.mode != "evaluate":
            raise ValueError("evaluation_approval_requires_evaluation_mode")
        adapter = calibration = None
        if args.mode == "evaluate":
            if not args.evaluation_input_approved:
                raise ValueError("separate_evaluation_input_approval_required")
            if (args.adapter or args.calibration) and args.checkpoint_dir is None:
                raise ValueError("local_checkpoint_mirror_required")
            if args.checkpoint_dir is not None:
                adapter = checkpoint_path(args.checkpoint_dir, args.adapter)
                calibration = checkpoint_path(args.checkpoint_dir, args.calibration)
            from policy_trace_monitor.evaluate import validate_evaluation_inputs
            validate_evaluation_inputs(config, args.data_dir, args.split, adapter, calibration, require_credentials=False)
        else:
            if args.split or args.adapter or args.calibration or args.checkpoint_dir or args.evaluation_input_approved:
                raise ValueError("evaluation_flags_require_evaluate_mode")
            validate_training_inputs(config, args.data_dir, require_credentials=False)
        if config["tracking"]["mode"] == "online" and not launch["wandb_secret"]:
            raise ValueError("approved_online_secret_required")
        if config["tracking"]["mode"] != "online" and launch["wandb_secret"]:
            raise ValueError("offline_must_not_mount_online_secret")
        if args.command == "preflight":
            emit({"status": "local_preflight_passed_remote_unverified", "gpu": launch["gpu"], "cpu": launch["cpu"],
                  "memory_mb": launch["memory_mb"], "purpose": config["run_kind"], "timeout": launch["timeout"], "max_starts": launch["max_starts"],
                  "potential_charge_usd": launch["potential_charge_usd"], "remaining_envelope_usd": launch["remaining_envelope_usd"]})
            return 0
        if args.command == "upload":
            if args.mode == "evaluate":
                if not args.data_upload_approved:
                    raise ValueError("separate_data_upload_approval_required")
                files = evaluation_upload_files(config, args.data_dir, args.split, args.evaluation_input_approved,
                                                adapter, calibration, require_credentials=False)
            else:
                files = training_upload_files(config, args.data_dir, args.data_upload_approved, require_credentials=False)
            os.environ["MODAL_PROFILE"] = launch["profile"]
            import modal
            from modal.config import _set_profile
            _set_profile(launch["profile"])
            volume = modal.Volume.from_name(launch["data_volume"], environment_name=launch["environment"], create_if_missing=False)
            with volume.batch_upload(force=False) as batch:
                for path in files:
                    batch.put_file(path, f"/{args.data_subdir}/{path.name}")
            emit({"status": "uploaded", "files": len(files)})
            return 0
        safe_output(args.receipt)
        if args.receipt.exists():
            raise ValueError("existing_receipt_will_not_be_overwritten")
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        if args.mode == "evaluate" and args.stop_after_checkpoint is not None:
            raise ValueError("evaluation_cannot_stop_training_checkpoint")
        if args.stop_after_checkpoint is not None and (args.stop_after_checkpoint <= 0 or
            args.stop_after_checkpoint % config["save_steps"] or args.stop_after_checkpoint >= config["max_steps"]):
            raise ValueError("stop_requires_intermediate_checkpoint_step")
        with tempfile.TemporaryDirectory(prefix="trace-job-") as directory:
            bundle = Path(directory).resolve() / "bundle"
            stage_bundle(ROOT, bundle)
            app, job, _ = create_app(launch, bundle)
            with app.run(detach=True, environment_name=launch["environment"]):
                receipt = {"app_id": app.app_id, "call_id": None, "run_id": args.run_id,
                           "profile": launch["profile"], "environment": launch["environment"], "account": launch["account"]}
                atomic_json(args.receipt, receipt)
                call = job.spawn(args.mode, config, launch, args.data_subdir, args.run_id, args.stop_after_checkpoint,
                                 args.split, args.adapter, args.calibration)
                receipt["call_id"] = call.object_id
                atomic_json(args.receipt, receipt)
            emit({"status": "submitted", "app_id": receipt["app_id"], "call_id": receipt["call_id"], "receipt": str(args.receipt)})
        return 0
    except Exception as error:
        code = str(error) if type(error) is ValueError and re.fullmatch(r"[a-zA-Z0-9_:]+", str(error)) else "launcher_failed"
        emit({"error": code, "help": "Resolve approvals/resources/budget and prepared inputs; inspect saved App/call IDs after submission errors."})
        return 1


if __name__ == "__main__":
    sys.exit(main())
