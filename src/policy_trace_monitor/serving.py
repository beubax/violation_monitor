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
LOADER_SHA256 = "3b73db2d49d79fdd181331ca3cc86ceed4457e4cccff1192dfc78f57c82adcad"
PACKED_TARGETS = {"qkv_proj": ["q_proj", "k_proj", "v_proj"],
                  "gate_up_proj": ["gate_proj", "up_proj"],
                  "o_proj": ["o_proj"], "down_proj": ["down_proj"]}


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
    mode = config.get("execution_mode", "eager")
    if mode not in ("eager", "piecewise"):
        raise ValueError("unsupported_execution_mode")
    if config.get("structured_outputs_backend", "xgrammar") != "xgrammar":
        raise ValueError("unsupported_structured_outputs_backend")
    quantization = dict(load_in_4bit=True, bnb_4bit_quant_type="nf4",
                        bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype="bfloat16")
    if (config.get("quantization", quantization) != quantization
            or config.get("kv_cache_dtype", "bfloat16") != "bfloat16"):
        raise ValueError("unsupported_quantization_or_kv_dtype")
    if config.get("gpu_memory_utilization", 0.8) != 0.8:
        raise ValueError("unsupported_gpu_memory_utilization")
    lora = dict(name=MODELS[1], path=release["adapter_path"], base_model_name=MODEL_ID)
    return ["--model", MODEL_ID, "--revision", MODEL_REVISION, "--tokenizer-revision", MODEL_REVISION,
            "--served-model-name", MODELS[0], "--quantization", "bitsandbytes", "--load-format", "bitsandbytes",
            "--dtype", "bfloat16", "--kv-cache-dtype", "auto", "--enable-lora", "--max-lora-rank", "16",
            "--max-loras", "1", "--lora-modules", json.dumps(lora, sort_keys=True),
            "--max-model-len", str(limit), "--max-num-seqs", "1", "--gpu-memory-utilization", "0.8", "--enable-chunked-prefill",
            "--enable-prefix-caching", "--no-enable-log-requests", "--no-enable-log-outputs",
            "--disable-uvicorn-access-log", "--no-trust-request-chat-template", "--no-enable-prompt-embeds",
            "--structured-outputs-config", '{"backend":"xgrammar"}',
            "--worker-extension-cls", "policy_trace_monitor.serving.RuntimeVerifier",
            "--generation-config", "vllm"] + (
                ["--enforce-eager"] if mode == "eager" else
                ["--compilation-config", '{"mode":3,"cudagraph_mode":"PIECEWISE"}'])


def runtime_release(config: dict, mount_root: Path) -> dict:
    """Resolve only the trusted Modal mount root; descendants remain fail-closed."""
    import re

    release_id = config.get("release_id", "")
    if not isinstance(release_id, str) or not re.fullmatch(r"[0-9a-f]{64}", release_id):
        raise ValueError("invalid_runtime_release_id")
    directory = Path(mount_root).resolve(strict=True) / release_id
    safe_file(directory / "release.json")
    return dict(read_json(directory / "release.json"), adapter_path=str(directory))


def _verify_active_lora(manager, name, aa, bb) -> None:
    """Compare TP1 active buffers with checkpoint-verified weights, including padding.

    verify_runtime separately requires real CUDA BF16 buffers before GPU proof.
    """
    import torch

    module = manager.modules.get(name)
    slot = manager.lora_index_to_id.index(1)
    if (module is None or len(getattr(module, "lora_a_stacked", ())) != len(aa)
            or len(getattr(module, "lora_b_stacked", ())) != len(bb)):
        raise ValueError("runtime_active_lora_buffers_missing")
    # v0.11.2 set_lora resets the slot, then copies each TP1 slice into its top-left corner.
    for stacks, weights in ((module.lora_a_stacked, aa), (module.lora_b_stacked, bb)):
        for stack, weight in zip(stacks, weights):
            if (not isinstance(stack, torch.Tensor) or stack.ndim != 4
                    or stack.shape[0] <= slot or stack.shape[1] != 1
                    or stack.shape[2] < weight.shape[0] or stack.shape[3] < weight.shape[1]):
                raise ValueError("runtime_active_lora_layout_mismatch")
            actual = stack[slot, 0].cpu()
            expected = torch.zeros_like(actual)
            expected[:weight.shape[0], :weight.shape[1]] = weight.cpu()
            if not torch.equal(actual, expected):
                raise ValueError("runtime_active_lora_checkpoint_provenance_failed")


def verify_runtime(model, adapter: dict) -> dict:
    """Audit an actual GPUModelRunner; execute bounded proofs, never trust flags.

    Task7 calls this after loading/activating static LoRA id 1 and allocating KV.
    All NF4 states are inspected; first/last-layer shards are compared to the
    pinned cached base. CPU fixtures can exercise rejection, never GPU proof.
    """
    try:
        base = model.get_model()
        if base.quant_config.get_name() != "bitsandbytes":
            raise ValueError("runtime_quantizer_mismatch")
        groups, states = {}, {}
        for name, weight in base.named_parameters():
            canonical = name.replace(".base_layer", "")
            projection = canonical.split(".")[-2]
            if (not canonical.startswith("model.layers.") or not canonical.endswith(".weight")
                    or projection not in PACKED_TARGETS):
                continue
            layer = int(canonical.split(".")[2])
            quant_states = getattr(weight, "bnb_quant_state", {})
            targets = PACKED_TARGETS[projection]
            if (str(weight.dtype) != "torch.uint8" or set(quant_states) != set(range(len(targets)))):
                raise ValueError("runtime_missing_quantized_targets")
            groups.setdefault(layer, set()).update(targets)
            for index, state in quant_states.items():
                if (state.quant_type != "nf4" or state.nested or state.state2 is not None
                        or state.offset is not None or str(state.dtype) != "torch.bfloat16"
                        or str(state.absmax.dtype) != "torch.float32"):
                    raise ValueError("runtime_nf4_or_expanded_scales_mismatch")
                states[(canonical, index)] = (weight, state, targets[index])
        layers = base.config.num_hidden_layers
        if set(groups) != set(range(layers)) or any(sorted(v) != TARGETS for v in groups.values()):
            raise ValueError("runtime_missing_quantized_targets")
        if not model.kv_caches or any(str(t.dtype) != "torch.bfloat16" for t in model.kv_caches):
            raise ValueError("runtime_kv_bf16_required")
        if not all(t.is_cuda for t in model.kv_caches):
            raise ValueError("runtime_cuda_proof_required")

        import copy
        import inspect
        from importlib.metadata import version
        import torch
        from bitsandbytes.functional import dequantize_4bit, dequantize_blockwise, get_4bit_type, quantize_4bit
        from huggingface_hub import snapshot_download
        from safetensors import safe_open
        from vllm.model_executor.model_loader.bitsandbytes_loader import BitsAndBytesModelLoader

        pins = {"vllm": "0.11.2+cu129", "bitsandbytes": "0.48.1", "torch": "2.9.0+cu129",
                "transformers": "4.57.1", "tokenizers": "0.22.1", "xgrammar": "0.1.25"}
        if any(version(k) != v for k, v in pins.items()):
            raise ValueError("runtime_version_mismatch")
        if file_hash(Path(inspect.getfile(BitsAndBytesModelLoader))) != LOADER_SHA256:
            raise ValueError("runtime_loader_source_mismatch")
        if (not all(isinstance(t, torch.Tensor) and t.is_cuda for t in model.kv_caches)
                or len(states) != layers * len(TARGETS)):
            raise ValueError("runtime_real_cuda_tensors_required")
        for weight, state, _ in states.values():
            if (not isinstance(weight, torch.Tensor) or not weight.is_cuda or state.blocksize != 64
                    or not state.absmax.is_cuda or not torch.isfinite(state.absmax).all().item()
                    or not torch.equal(state.code, get_4bit_type("nf4", device=weight.device))):
                raise ValueError("runtime_nf4_state_structure_mismatch")
        if (model.model_config.model != MODEL_ID or model.model_config.revision != MODEL_REVISION
                or model.vllm_config.parallel_config.tensor_parallel_size != 1):
            raise ValueError("runtime_base_identity_mismatch")
        identity = {k: v for k, v in adapter.items() if k != "adapter_path"}
        if (identity.get("model_id") != MODEL_ID or identity.get("model_revision") != MODEL_REVISION
                or identity.get("rank") != 16 or identity.get("target_modules") != TARGETS
                or identity.get("release_id") != fingerprint({k: v for k, v in identity.items()
                                                              if k != "release_id"})):
            raise ValueError("runtime_adapter_identity_mismatch")
        _verify_copy(Path(adapter["adapter_path"]), identity)
        manager = model.lora_manager._adapter_manager
        loaded = manager.get_adapter(1)
        if loaded is None or loaded.rank != 16 or 1 not in manager.lora_index_to_id:
            raise ValueError("runtime_loaded_adapter_required")
        observed, lora_groups = set(), {}
        checkpoint = Path(adapter["adapter_path"]) / "adapter_model.safetensors"
        with safe_open(str(checkpoint), framework="pt", device="cpu") as stream:
            checkpoint_keys = set(stream.keys())
        for name, lora in loaded.loras.items():
            targets = PACKED_TARGETS.get(name.split(".")[-1], [name.split(".")[-1]])
            aa = lora.lora_a if isinstance(lora.lora_a, list) else [lora.lora_a]
            bb = lora.lora_b if isinstance(lora.lora_b, list) else [lora.lora_b]
            if (lora.rank != 16 or len(aa) != len(targets) or len(bb) != len(targets)
                    or any(a is None or b is None or a.numel() == 0 or b.numel() == 0
                           or a.dtype != torch.bfloat16 or b.dtype != torch.bfloat16
                           for a, b in zip(aa, bb))):
                raise ValueError("runtime_lora_weights_required")
            with safe_open(str(checkpoint), framework="pt", device="cpu") as stream:
                for target, a, b in zip(targets, aa, bb):
                    source_name = name.rsplit(".", 1)[0] + "." + target
                    keys = [f"base_model.model.{source_name}.lora_{which}.weight" for which in ("A", "B")]
                    if not set(keys) <= checkpoint_keys:
                        raise ValueError("runtime_lora_checkpoint_provenance_missing")
                    expected_a = stream.get_tensor(keys[0]).to(dtype=torch.bfloat16)
                    expected_b = stream.get_tensor(keys[1]).to(dtype=torch.bfloat16) * 2
                    if not torch.equal(a.cpu(), expected_a) or not torch.equal(b.cpu(), expected_b):
                        raise ValueError("runtime_lora_checkpoint_provenance_failed")
            _verify_active_lora(manager, name, aa, bb)
            observed.update(targets)
            if not name.startswith("model.layers."):
                raise ValueError("runtime_unexpected_lora_target")
            lora_groups.setdefault(int(name.split(".")[2]), set()).update(targets)
        if (sorted(observed) != TARGETS or set(lora_groups) != set(range(layers))
                or any(sorted(v) != TARGETS for v in lora_groups.values())):
            raise ValueError("runtime_missing_lora_targets")
        stacks = [t for module in manager.modules.values()
                  for key in ("lora_a_stacked", "lora_b_stacked")
                  for t in getattr(module, key, [])]
        if not stacks or any(not t.is_cuda or t.dtype != torch.bfloat16 for t in stacks):
            raise ValueError("runtime_lora_cuda_bf16_required")

        def equality(packed, nested, expanded, *, observed_weight=None, index=0):
            decoded = dequantize_blockwise(nested.absmax, nested.state2) + nested.offset
            if not torch.equal(decoded.float(), expanded.absmax):
                raise ValueError("runtime_dq_scale_equality_failed")
            before = dequantize_4bit(packed, nested)
            after = dequantize_4bit(packed, expanded)
            if not torch.equal(before, after):
                raise ValueError("runtime_dq_weight_equality_failed")
            if observed_weight is not None:
                offsets = observed_weight.bnb_shard_offsets
                actual = observed_weight.flatten()[int(offsets[index]):int(offsets[index + 1])]
                if not torch.equal(packed.flatten(), actual):
                    raise ValueError("runtime_nf4_code_provenance_failed")

        device = model.kv_caches[0].device
        sample = torch.linspace(-2, 2, 4096, device=device, dtype=torch.bfloat16).reshape(64, 64)
        codes, nested = quantize_4bit(sample, compress_statistics=True, quant_type="nf4")
        expanded = copy.deepcopy(nested)
        # Invoke the pinned helper directly; do not replace or patch its behavior.
        loader = BitsAndBytesModelLoader(model.vllm_config.load_config)
        loader._dequantize_dq(expanded)
        equality(codes, nested, expanded)
        for rows in (1, 8):
            x = torch.ones((rows, 64), device=device, dtype=torch.bfloat16)
            import bitsandbytes
            if not torch.equal(bitsandbytes.matmul_4bit(x, codes.t(), nested),
                               bitsandbytes.matmul_4bit(x, codes.t(), expanded)):
                raise ValueError("runtime_dq_matmul_equality_failed")

        snapshot = Path(snapshot_download(MODEL_ID, revision=MODEL_REVISION, local_files_only=True))
        if snapshot.name != MODEL_REVISION:
            raise ValueError("runtime_reference_revision_mismatch")
        index_path = snapshot / "model.safetensors.index.json"
        weight_map = read_json(index_path)["weight_map"] if index_path.exists() else None
        checked = []
        # shortcut: first/last-layer provenance only, expand to all layers if a runtime mismatch appears.
        for (name, shard), (weight, state, target) in states.items():
            if int(name.split(".")[2]) not in (0, layers - 1):
                continue
            projection = name.split(".")[-2]
            source_name = name.replace(f".{projection}.weight", f".{target}.weight")
            filename = weight_map[source_name] if weight_map else "model.safetensors"
            with safe_open(str((snapshot / filename).resolve(strict=True)), framework="pt", device="cpu") as stream:
                source = stream.get_tensor(source_name).to(device=device, dtype=torch.bfloat16).contiguous()
            reference_codes, reference_state = quantize_4bit(source, compress_statistics=True, quant_type="nf4")
            equality(reference_codes, reference_state, state, observed_weight=weight, index=shard)
            if (reference_state.shape != state.shape or reference_state.blocksize != state.blocksize
                    or not torch.equal(reference_state.code, state.code)):
                raise ValueError("runtime_nf4_state_provenance_failed")
            checked.append(source_name)
            del source, reference_codes, reference_state
        return dict(quantizer="bitsandbytes", quant_type="nf4", compute_dtype="bfloat16",
                    kv_cache_dtype="bfloat16", scale_representation="expanded cached double-quantized scales",
                    loader_sha256=LOADER_SHA256, versions=pins, audited_states=len(states),
                    provenance_scope="first_and_last_layers", checked_shards=checked,
                    nested_expanded_equality=True, target_modules=sorted(observed), rank=loaded.rank,
                    loaded_adapter_equality=True, active_adapter_id=1,
                    release_id=adapter["release_id"], gpu_verified=True)
    except (AttributeError, KeyError, TypeError, ImportError, OSError) as error:
        raise ValueError("runtime_observation_or_proof_missing") from error


class RuntimeVerifier:
    """Explicit worker RPC proof hook for Task7; no extra HTTP route."""

    def verify_serving_runtime(self):
        config = read_json(Path("/opt/trace-examiner/configs/serve.json"))
        release = runtime_release(config, Path("/releases"))
        server_args(config, release)
        return verify_runtime(self.model_runner, release)

    def observe_serving_memory(self):
        """Named RPC keeps vLLM's secure serialization boundary enabled."""
        import resource
        import torch

        runner = self.model_runner
        return dict(peak_allocated_bytes=torch.cuda.max_memory_allocated(),
                    peak_reserved_bytes=torch.cuda.max_memory_reserved(),
                    free_total_bytes=torch.cuda.mem_get_info(),
                    kv_tensor_bytes=sum(t.numel() * t.element_size() for t in runner.kv_caches),
                    kv_capacity_tokens=runner.kv_cache_config.num_blocks * runner.vllm_config.cache_config.block_size,
                    worker_peak_host_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                    compilation=str(runner.vllm_config.compilation_config))
