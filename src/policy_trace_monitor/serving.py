"""Local immutable serving releases and full chat-template capacity checks."""
import json
from pathlib import Path

from .data import fingerprint
from .prompts import MODEL_ID, MODEL_REVISION, validate_model_revision
from .train import file_hash, read_json, safe_file


MODELS = ["qwen-base", "trace-examiner-v1"]
ADAPTER_FILES = {"adapter_config.json", "adapter_model.safetensors"}
TARGETS = sorted(["down_proj", "k_proj", "q_proj", "up_proj", "v_proj", "gate_proj", "o_proj"])
# max_position_embeddings in the pinned model's config.json.
NATIVE_CONTEXT = 262144
OUTPUT_TOKENS = 4096


def _verify_copy(directory: Path, identity: dict) -> None:
    try:
        safe_file(directory / "release.json")
        if read_json(directory / "release.json") != identity:
            raise ValueError("immutable_release_mismatch")
        if {p.name for p in directory.iterdir()} != ADAPTER_FILES | {"release.json"}:
            raise ValueError("immutable_release_mismatch")
        for name, digest in identity["adapter_files"].items():
            safe_file(directory / name)
            if file_hash(directory / name) != digest:
                raise ValueError("immutable_release_mismatch")
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("immutable_release_mismatch") from None


def validate_release(adapter_dir: Path, manifest: dict) -> dict:
    """Check the original final marker and completed run before an exclusive copy.

    manifest pins model_id/revision, run_id, global_step, fingerprints,
    adapter_files, adapter_manifest_sha256 and the local release_root.
    """
    try:
        adapter_dir = Path(adapter_dir)
        validate_model_revision(manifest["model_revision"])
        if manifest["model_id"] != MODEL_ID:
            raise ValueError("release_model_mismatch")
        for name in ADAPTER_FILES | {"adapter_manifest.json"}:
            safe_file(adapter_dir / name)
        safe_file(adapter_dir.parent / "run_manifest.json")
        marker = read_json(adapter_dir / "adapter_manifest.json")
        run = read_json(adapter_dir.parent / "run_manifest.json")
        identities = manifest["fingerprints"]
        step = manifest["global_step"]
        if (type(step) is not int or step <= 0
                or identities.get("model") != fingerprint([MODEL_ID, MODEL_REVISION])
                or marker.get("fingerprints") != identities or run.get("fingerprints") != identities
                or marker.get("global_step") != step or run.get("last_step") != step
                or run.get("run_id") != manifest["run_id"] or run.get("status") != "complete"
                or run.get("result", {}).get("status") != "complete"
                or run["result"].get("global_step") != step):
            raise ValueError("release_training_identity_mismatch")
        if file_hash(adapter_dir / "adapter_manifest.json") != manifest["adapter_manifest_sha256"]:
            raise ValueError("release_final_marker_mismatch")
        hashes = manifest["adapter_files"]
        if set(hashes) != ADAPTER_FILES:
            raise ValueError("release_adapter_files_required")
        for name, digest in hashes.items():
            path = adapter_dir / name
            if marker.get("files", {}).get(name) != digest or not path.stat().st_size or file_hash(path) != digest:
                raise ValueError("release_adapter_hash_mismatch")
        adapter = read_json(adapter_dir / "adapter_config.json")
        expected = dict(base_model_name_or_path=MODEL_ID, r=16, lora_alpha=32,
                        lora_dropout=0.05, peft_type="LORA", task_type="CAUSAL_LM", bias="none")
        if (any(adapter.get(key) != value for key, value in expected.items())
                or adapter.get("revision") not in (None, MODEL_REVISION)
                or sorted(adapter.get("target_modules", [])) != TARGETS
                or adapter.get("rank_pattern") or adapter.get("alpha_pattern")
                or adapter.get("use_dora", False)):
            raise ValueError("release_adapter_identity_mismatch")
        identity = dict(model_id=MODEL_ID, model_revision=MODEL_REVISION,
                        run_id=manifest["run_id"], global_step=step, fingerprints=identities,
                        adapter_files=hashes, adapter_manifest_sha256=manifest["adapter_manifest_sha256"],
                        rank=16, alpha=32, dropout=0.05, target_modules=TARGETS)
        identity["release_id"] = fingerprint(identity)
        root = Path(manifest["release_root"])
        if root.is_symlink() or any(parent.is_symlink() for parent in root.parents):
            raise ValueError("unsafe_release_root")
        destination = root / identity["release_id"]
        if destination.resolve() == adapter_dir.resolve():
            raise ValueError("distinct_release_directory_required")
        root.mkdir(parents=True, exist_ok=True)
        try:
            destination.mkdir()
        except FileExistsError:
            _verify_copy(destination, identity)
        else:
            # Exclusive creation fails closed on partial copies; never repair by overwriting.
            for name in sorted(ADAPTER_FILES):
                with (adapter_dir / name).open("rb") as source, (destination / name).open("xb") as target:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        target.write(chunk)
                if file_hash(destination / name) != hashes[name]:
                    raise ValueError("release_changed_during_copy")
            with (destination / "release.json").open("x", encoding="utf-8") as stream:
                json.dump(identity, stream, sort_keys=True, indent=2)
            _verify_copy(destination, identity)
        return dict(identity, adapter_path=str(destination.resolve()))
    except (OSError, KeyError, TypeError, AttributeError):
        raise ValueError("invalid_release_manifest") from None


def _input_tokens(request: dict, tokenizer) -> int:
    if (not isinstance(request, dict)
            or set(request) != {"model", "messages", "response_format", "temperature", "max_tokens"}
            or request["model"] not in MODELS or request["temperature"] != 0
            or type(request["max_tokens"]) is not int or request["max_tokens"] <= 0):
        raise ValueError("invalid_serving_request")
    messages, response = request["messages"], request["response_format"]
    if (not isinstance(messages, list) or not messages
            or any(not isinstance(message, dict) or set(message) != {"role", "content"}
                   or message["role"] not in ("system", "user", "assistant")
                   or not isinstance(message["content"], str) for message in messages)
            or not isinstance(response, dict) or response.get("type") != "json_schema"
            or not isinstance(response.get("json_schema"), dict)
            or not isinstance(response.get("json_schema", {}).get("schema"), dict)):
        raise ValueError("invalid_serving_messages_or_schema")
    return len(tokenizer.apply_chat_template(messages, tokenize=True, add_generation_prompt=True))


def validate_request_budget(request: dict, tokenizer, *, max_model_len: int) -> int:
    """Return full input length, rejecting overflow without editing any request."""
    if type(max_model_len) is not int or not 0 < max_model_len <= NATIVE_CONTEXT:
        raise ValueError("invalid_native_context_limit")
    count = _input_tokens(request, tokenizer)
    if count + request["max_tokens"] > max_model_len:
        raise ValueError("overlength_request")
    return count


def measure_context(requests: list[dict], tokenizer, *, max_tokens: int) -> dict:
    """Count actual chat templates; report only hashes/counts, never evidence."""
    if not requests or type(max_tokens) is not int or max_tokens != OUTPUT_TOKENS:
        raise ValueError("serving_output_allowance_required")
    entries, counts = {}, []
    for request in requests:
        count = _input_tokens(request, tokenizer)
        if request["max_tokens"] != max_tokens:
            raise ValueError("serving_output_allowance_mismatch")
        digest = fingerprint({key: value for key, value in request.items() if key != "model"})
        entries[digest] = dict(input_tokens=count, max_tokens=max_tokens, total_tokens=count + max_tokens)
        counts.append(count)
    limit = ((max(counts) + max_tokens + 1023) // 1024) * 1024
    if limit > NATIVE_CONTEXT:
        raise ValueError("native_context_exceeded")
    config = dict(model_id=MODEL_ID, model_revision=MODEL_REVISION, max_tokens=max_tokens,
                  max_model_len=limit, native_context_limit=NATIVE_CONTEXT,
                  chat_template_hash=fingerprint(tokenizer.chat_template))
    return dict(config, schema_version="serving-context-v1", config_hash=fingerprint(config),
                request_count=len(requests), max_input_tokens=max(counts),
                total_input_tokens=sum(counts), requests=entries, gpu_fit="unverified")


def server_args(config: dict, release: dict) -> list[str]:
    """Static vLLM model/LoRA allowlist; no caller-controlled extra arguments."""
    validate_model_revision(config.get("model_revision"))
    limit = config.get("max_model_len")
    if (config.get("model_id") != MODEL_ID or config.get("served_model_names") != MODELS
            or config.get("max_tokens") != OUTPUT_TOKENS or type(limit) is not int
            or not OUTPUT_TOKENS < limit <= NATIVE_CONTEXT or limit % 1024
            or release.get("model_id") != MODEL_ID or release.get("model_revision") != MODEL_REVISION
            or release.get("rank") != 16 or release.get("target_modules") != TARGETS
            or any(config.get(key) != release.get(key) for key in
                   ("adapter_files", "adapter_manifest_sha256", "fingerprints", "run_id", "global_step"))
            or ("release_id" in config and config["release_id"] != release.get("release_id"))):
        raise ValueError("serving_identity_or_context_mismatch")
    identity = {key: value for key, value in release.items() if key not in ("adapter_path", "release_id")}
    if release.get("release_id") != fingerprint(identity):
        raise ValueError("release_identity_hash_mismatch")
    _verify_copy(Path(release["adapter_path"]), dict(identity, release_id=release["release_id"]))
    lora = dict(name=MODELS[1], path=release["adapter_path"], base_model_name=MODEL_ID)
    return ["--model", MODEL_ID, "--revision", MODEL_REVISION, "--tokenizer-revision", MODEL_REVISION,
            "--served-model-name", MODELS[0], "--quantization", "bitsandbytes", "--load-format", "bitsandbytes",
            "--dtype", "bfloat16", "--kv-cache-dtype", "auto", "--enable-lora", "--max-lora-rank", "16",
            "--max-loras", "1", "--lora-modules", json.dumps(lora, sort_keys=True),
            "--max-model-len", str(limit), "--max-num-seqs", "1", "--enable-chunked-prefill",
            "--enable-prefix-caching", "--enforce-eager", "--disable-log-requests", "--generation-config", "vllm"]
