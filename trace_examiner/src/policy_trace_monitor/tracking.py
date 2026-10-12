"""Allowlisted tracking; durable local records are the source of truth."""
import json
import math
import multiprocessing
import os
from pathlib import Path
import queue
import uuid

from .data import write_json

METRICS = {"loss", "learning_rate", "grad_norm", "epoch", "eval_loss", "eval_runtime", "eval_samples_per_second",
           "eval_steps_per_second", "train_loss", "train_runtime", "train_samples_per_second", "train_steps_per_second",
           "gpu_peak_allocated_bytes", "gpu_peak_reserved_bytes", "segment_optimizer_steps_per_second",
           "evaluation_accuracy", "evaluation_macro_f1", "evaluation_violation_precision", "evaluation_violation_recall",
           "evaluation_fpr", "evaluation_auroc", "evaluation_auprc", "evaluation_brier", "evaluation_ece", "evaluation_count",
           "evaluation_tn", "evaluation_fp", "evaluation_fn", "evaluation_tp", "evaluation_coverage", "evaluation_excluded_count",
           "examples_per_second", "batch_latency_p50_seconds", "batch_latency_p95_seconds", "inference_seconds"}
CONFIG_FIELDS = {"track_id", "model_revision", "prompt_fingerprint", "dataset_fingerprint", "learning_rate", "seed", "max_length",
                 "gradient_accumulation_steps", "max_steps", "run_kind", "experiment_id", "model_fingerprint",
                 "checkpoint_fingerprint", "split_fingerprint", "scoring_fingerprint", "calibration_fingerprint",
                 "selection_fingerprint", "split_name", "model_kind"}
SDK_WAIT_SECONDS = 15


def atomic_json(path: Path, value) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    write_json(temporary, value)
    temporary.replace(path)


def validate_tracking(settings: dict, *, require_credentials: bool = True) -> None:
    if not isinstance(settings, dict) or settings.get("mode") not in ("disabled", "offline", "online"):
        raise ValueError("explicit_tracking_mode_required")
    if settings["mode"] == "online":
        if not settings.get("project") or not settings.get("entity") or settings.get("private_project_approved") is not True:
            raise ValueError("online_tracking_private_project_approval_required")
        if require_credentials and not os.environ.get("WANDB_API_KEY"):
            raise ValueError("online_tracking_credentials_required")


def metric_payload(metrics: dict, step: int) -> dict:
    return {**{key: value for key, value in metrics.items() if key in METRICS and type(value) in (int, float)
               and math.isfinite(value)}, "optimizer_step": step}


def _sdk_worker(events, responses, init_args):
    """Isolate SDK waits: pinned finish() has no public bounded-wait option."""
    operation = "init"
    try:
        for key in list(os.environ):
            if key.startswith("WANDB_") and (key != "WANDB_API_KEY" or init_args["mode"] == "offline"):
                del os.environ[key]
        os.chdir(init_args["dir"])
        os.environ.update(WANDB_CONFIG_DIR=str(Path(init_args["dir"]) / "isolated-config"), WANDB_LOG_MODEL="false",
                          WANDB_WATCH="false", WANDB_ERROR_REPORTING="false")
        import wandb
        settings = wandb.Settings(console="off", disable_code=True, save_code=False, disable_git=True,
                                  x_disable_stats=True, x_disable_meta=True, x_disable_machine_info=True,
                                  config_paths=[], sagemaker_disable=True,
                                  init_timeout=10, login_timeout=5, x_service_wait=10, quiet=True, silent=True,
                                  x_graphql_timeout_seconds=5, x_graphql_retry_max=0,
                                  x_file_stream_timeout_seconds=5, x_file_stream_retry_max=0)
        run = wandb.init(**init_args, settings=settings)
        run.define_metric("optimizer_step")
        for metric in sorted(METRICS):
            run.define_metric(metric, step_metric="optimizer_step")
        responses.put({"ready": True})
        while True:
            operation, payload = events.get()
            if operation == "finish":
                run.finish()
                return
            run.log(payload)
    except Exception as error:
        responses.put({"operation": operation, "type": type(error).__name__})


class Recorder:
    def __init__(self, output_dir: Path, settings: dict, manifest: dict, *, config=None, resumed_step=0, persist=None):
        validate_tracking(settings)
        output_dir = output_dir.resolve()
        self.output_dir, self.manifest, self.persist = output_dir, manifest, persist
        self.sdk_process = None
        self.events = self.responses = None
        self.segment_id = uuid.uuid4().hex
        attempt = manifest.get("attempts", [{}])[-1]
        self.provenance = {"segment_id": self.segment_id, "attempt_id": attempt.get("attempt_id", self.segment_id),
                           "resumed_from_step": resumed_step, "previous_observed_step": manifest.get("last_step", 0),
                           "rollback_steps": max(0, manifest.get("last_step", 0) - resumed_step)}
        if manifest.get("attempts"):
            attempt["segment_id"] = self.segment_id
        output_dir.mkdir(parents=True, exist_ok=True)
        self.save_manifest()
        if settings["mode"] == "disabled":
            return
        segment_id = self.segment_id
        segment_dir = output_dir / "tracking" / segment_id
        segment_dir.mkdir(parents=True)
        offline = settings["mode"] == "offline"
        sdk_id = segment_id if offline else manifest["run_id"]
        segment = {"directory": str(segment_dir), "sdk_run_id": sdk_id, "mode": settings["mode"],
                   "resumed_step": resumed_step, "logical_run_id": manifest["run_id"], "segment_id": segment_id,
                   "previous_observed_step": manifest.get("last_step", 0),
                   "rollback_steps": max(0, manifest.get("last_step", 0) - resumed_step)}
        manifest.setdefault("segments", []).append(segment)
        self.save_manifest()
        failure = None
        try:
            safe_config = {key: value for key, value in (config or {}).items() if key in CONFIG_FIELDS}
            safe_config["logical_run_id"] = manifest["run_id"]
            safe_config["segment_id"] = segment_id
            safe_config.update(self.provenance)
            init_args = dict(mode=settings["mode"], project=settings.get("project") or "trace-examiner-local",
                             entity=settings.get("entity"), group=settings.get("group"), id=sdk_id,
                             dir=str(segment_dir), config=safe_config,
                             resume=None if offline else ("must" if resumed_step else "never"))
            context = multiprocessing.get_context("spawn")
            self.events, self.responses = context.Queue(maxsize=8), context.Queue(maxsize=8)
            self.sdk_process = context.Process(target=_sdk_worker, args=(self.events, self.responses, init_args), daemon=True)
            self.sdk_process.start()
            response = self.responses.get(timeout=SDK_WAIT_SECONDS)
            if not response.get("ready"):
                failure = (response["operation"], response["type"])
        except queue.Empty:
            failure = ("init", "TimeoutError")
        except Exception as error:
            failure = ("init", type(error).__name__)
        if failure:
            self.failure(*failure)

    def save_manifest(self):
        atomic_json(self.output_dir / "run_manifest.json", self.manifest)
        if self.persist:
            self.persist()

    def failure(self, operation, error_type):
        # Exception text can contain credential values; store only its class.
        self.manifest.setdefault("tracking_errors", []).append({"operation": operation, "type": error_type})
        self.stop_worker()
        self.save_manifest()

    def stop_worker(self):
        if self.sdk_process:
            if self.sdk_process.pid is not None:
                if self.sdk_process.is_alive():
                    self.sdk_process.terminate()
                self.sdk_process.join(timeout=1)
                if self.sdk_process.is_alive():
                    self.sdk_process.kill()
                    self.sdk_process.join(timeout=1)
            self.sdk_process = None
        for channel in (self.events, self.responses):
            if channel:
                channel.cancel_join_thread()
                channel.close()

    def send(self, operation, payload=None):
        if not self.sdk_process:
            return
        try:
            response = self.responses.get_nowait()
        except queue.Empty:
            response = None
        if response:
            self.failure(response["operation"], response["type"])
        elif not self.sdk_process.is_alive():
            self.failure(operation, "WorkerExited")
        else:
            try:
                self.events.put_nowait((operation, payload))
            except queue.Full:
                self.failure(operation, "QueueFull")

    def log(self, metrics: dict, step: int):
        payload = metric_payload(metrics, step)
        with (self.output_dir / "metrics.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({**payload, **self.provenance}, allow_nan=False) + "\n")
        self.manifest["last_step"] = max(self.manifest.get("last_step", 0), step)
        self.save_manifest()
        self.send("log", {**payload, "segment_id": self.segment_id})

    def finish(self):
        self.send("finish")
        if self.sdk_process:
            self.sdk_process.join(timeout=SDK_WAIT_SECONDS)
            if self.sdk_process.is_alive():
                self.failure("finish", "TimeoutError")
            else:
                try:
                    response = self.responses.get_nowait()
                except queue.Empty:
                    response = None
                if response:
                    self.failure(response["operation"], response["type"])
                elif self.sdk_process.exitcode:
                    self.failure("finish", "WorkerExited")
                self.stop_worker()
        self.save_manifest()
