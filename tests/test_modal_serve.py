"""Local declarations and CPU guard fixtures are not GPU compatibility proof."""
import ast
import importlib.util
import json
from pathlib import Path
import socket
from types import SimpleNamespace

import pytest

from policy_trace_monitor import serving
from test_serving import adapter

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def declaration(monkeypatch):
    import modal

    calls = {}
    for owner, name in [(modal.App, "function"), (modal, "web_server"),
                        (modal.Image, "from_registry"), (modal.Volume, "from_name"),
                        (modal.Volume, "with_mount_options")]:
        original = getattr(owner, name)

        def record(*args, _name=name, _original=original, **kwargs):
            calls.setdefault(_name, []).append((args, kwargs))
            return _original(*args, **kwargs)

        monkeypatch.setattr(owner, name, record)
    monkeypatch.setattr(socket.socket, "connect", lambda *a: pytest.fail("network during import"))
    spec = importlib.util.spec_from_file_location("modal_serve", ROOT / "scripts/modal_serve.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, calls


def test_modal_declaration_auth_and_scale(declaration):
    module, calls = declaration
    assert module.app.name == "trace-examiner-serve"
    options = calls["function"][0][1]
    for key, value in dict(gpu="L4", min_containers=0, max_containers=1,
                           scaledown_window=60, timeout=1800, cpu=2, memory=16384,
                           include_source=False, serialized=True).items():
        assert options[key] == value
    assert calls["web_server"] == [((8000,), dict(requires_proxy_auth=True, startup_timeout=900))]
    assert len(calls["from_name"]) == 3
    assert all(kwargs["create_if_missing"] is False for _, kwargs in calls["from_name"])
    assert set(options["volumes"]) == {"/model-cache", "/compile-cache", "/releases"}
    assert calls["with_mount_options"][0][1] == {"read_only": True}
    assert module.RUNTIME_ENV["VLLM_ALLOW_RUNTIME_LORA_UPDATING"] == "0"
    assert module.RUNTIME_ENV["VLLM_PLUGINS"] == ""
    assert "@sha256:" in calls["from_registry"][0][0][0]


def test_source_upload_allowlist(declaration, tmp_path):
    module, _ = declaration
    files = set(module.SOURCE_FILES)
    closure, todo = set(), ["serving"]
    while todo:
        name = todo.pop()
        path = f"src/policy_trace_monitor/{name}.py"
        if path in closure:
            continue
        closure.add(path)
        for node in ast.walk(ast.parse((ROOT / path).read_text())):
            if isinstance(node, ast.ImportFrom) and node.level:
                todo.append(node.module.split(".")[0] if node.module else "__init__")
    assert files == closure | {"scripts/modal_serve.py", "configs/serve.json", "serving/requirements.lock"}
    assert all((ROOT / path).is_file() and not (ROOT / path).is_symlink() for path in files)
    # Import the real helper closure in a process isolated from the repository.
    import subprocess
    import sys
    import shutil
    for path in closure:
        destination = tmp_path / Path(path).relative_to("src")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, destination)
    subprocess.run([sys.executable, "-I", "-c",
                    f"import sys; sys.path.insert(0, {str(tmp_path)!r}); import policy_trace_monitor.serving"],
                   cwd=tmp_path, check=True)


def test_runtime_mount_root_is_resolved_before_descendants(declaration, adapter, tmp_path):
    module, _ = declaration
    directory, config = adapter
    release = serving.validate_release(directory, config)
    config.update(max_model_len=5120, max_tokens=4096, served_model_names=serving.MODELS,
                  release_id=release["release_id"])
    mount = tmp_path / "modal-mount"
    mount.symlink_to(config["release_root"], target_is_directory=True)
    args = serving.server_args(config, module.runtime_release(config, mount))
    assert "--enforce-eager" in args and "--no-enable-log-requests" in args
    assert "--disable-uvicorn-access-log" in args
    assert json.loads(args[args.index("--structured-outputs-config") + 1]) == {"backend": "xgrammar"}
    optimized = serving.server_args(dict(config, execution_mode="piecewise"), release)
    assert "--enforce-eager" not in optimized
    assert json.loads(optimized[optimized.index("--compilation-config") + 1]) == {
        "mode": 3, "cudagraph_mode": "PIECEWISE"}
    with pytest.raises(ValueError, match="execution_mode"):
        serving.server_args(dict(config, execution_mode="--arbitrary"), release)
    with pytest.raises(ValueError, match="quantization"):
        serving.server_args(dict(config, quantization={"bnb_4bit_quant_type": "fp4"}), release)
    with pytest.raises(ValueError, match="quantization"):
        serving.server_args(dict(config, kv_cache_dtype="float16"), release)
    with pytest.raises(ValueError):
        module.runtime_release(dict(config, release_id="../outside"), mount)
    weights = Path(release["adapter_path"]) / "adapter_model.safetensors"
    real = tmp_path / "external_weights"
    weights.rename(real)
    weights.symlink_to(real)
    with pytest.raises(ValueError, match="immutable"):
        serving.server_args(config, module.runtime_release(config, mount))


def runtime_fixture():
    state = SimpleNamespace(quant_type="nf4", nested=False, state2=None, offset=None,
                            dtype="torch.bfloat16", absmax=SimpleNamespace(dtype="torch.float32"))
    parameters = [(f"model.layers.0.{part}.weight", SimpleNamespace(
        bnb_quant_state={i: state for i in range(count)}, dtype="torch.uint8"))
        for part, count in [("self_attn.qkv_proj", 3), ("self_attn.o_proj", 1),
                            ("mlp.gate_up_proj", 2), ("mlp.down_proj", 1)]]
    model = SimpleNamespace(quant_config=SimpleNamespace(get_name=lambda: "bitsandbytes"),
                            config=SimpleNamespace(num_hidden_layers=1),
                            named_parameters=lambda: iter(parameters))
    runner = SimpleNamespace(get_model=lambda: model, kv_caches=[SimpleNamespace(
        dtype="torch.bfloat16", is_cuda=False)])
    return runner, model, parameters, state


@pytest.mark.parametrize("change", ["quantizer", "targets", "nf4", "scales", "bf16", "cpu"])
def test_runtime_rejects_wrong_quantizer_or_missing_targets(change):
    runner, model, parameters, state = runtime_fixture()
    if change == "quantizer":
        model.quant_config.get_name = lambda: "awq"
    elif change == "targets":
        parameters.pop()
    elif change == "nf4":
        state.quant_type = "fp4"
    elif change == "scales":
        state.absmax.dtype = "torch.float16"
    elif change == "bf16":
        runner.kv_caches[0].dtype = "torch.float16"
    with pytest.raises(ValueError):
        serving.verify_runtime(runner, {})


def test_runtime_config_booleans_cannot_supply_proof():
    runner, _, _, _ = runtime_fixture()
    with pytest.raises(ValueError):
        serving.verify_runtime(runner, dict(load_in_4bit=True,
            bnb_4bit_use_double_quant=True, gpu_verified=True))


@pytest.fixture
def active_lora():
    import torch

    manager = SimpleNamespace(lora_index_to_id=[None, 1], modules={})
    registered = {}
    for projection, targets in serving.PACKED_TARGETS.items():
        name = f"model.layers.0.self_attn.{projection}"
        aa = [torch.full((16, 5), i + 1, dtype=torch.bfloat16) for i in range(len(targets))]
        bb = [torch.full((7 if i == 0 else 3, 16), (i + 1) * 2, dtype=torch.bfloat16)
              for i in range(len(targets))]
        module = SimpleNamespace(lora_a_stacked=[], lora_b_stacked=[])
        for a, b in zip(aa, bb):
            a_stack = torch.zeros((2, 1, 32, 5), dtype=torch.bfloat16)
            b_stack = torch.zeros((2, 1, b.shape[0], 32), dtype=torch.bfloat16)
            a_stack[1, 0, :16, :] = a
            b_stack[1, 0, :, :16] = b
            module.lora_a_stacked.append(a_stack)
            module.lora_b_stacked.append(b_stack)
        manager.modules[name] = module
        registered[name] = (aa, bb)
    return manager, registered


def test_active_lora_checkpoint_equality_accepts_packed_padded_selected_slot(active_lora):
    manager, registered = active_lora
    for name, (aa, bb) in registered.items():
        serving._verify_active_lora(manager, name, aa, bb)


@pytest.mark.parametrize("projection", serving.PACKED_TARGETS)
@pytest.mark.parametrize("which", ["a", "b", "padding", "missing_module", "missing_slice", "shape"])
def test_active_lora_rejects_changed_buffer_with_registered_weights_intact(active_lora, projection, which):
    import torch

    manager, registered = active_lora
    name = f"model.layers.0.self_attn.{projection}"
    aa, bb = registered[name]
    before = [t.clone() for t in aa + bb]
    module = manager.modules[name]
    if which in ("a", "b"):
        getattr(module, f"lora_{which}_stacked")[-1][1].zero_()
    elif which == "padding":
        module.lora_b_stacked[-1][1, 0, 0, -1] = 1
    elif which == "missing_module":
        del manager.modules[name]
    elif which == "missing_slice":
        module.lora_a_stacked.pop()
    else:
        module.lora_a_stacked[-1] = module.lora_a_stacked[-1][:, :, :8]
    with pytest.raises(ValueError, match="runtime_active_lora"):
        serving._verify_active_lora(manager, name, aa, bb)
    assert all(torch.equal(t, original) for t, original in zip(aa + bb, before))


def test_startup_overrides_inherited_environment(declaration, adapter, monkeypatch):
    import subprocess
    module, _ = declaration
    directory, config = adapter
    release = serving.validate_release(directory, config)
    config.update(max_model_len=5120, max_tokens=4096, served_model_names=serving.MODELS)
    monkeypatch.setattr(module, "CONFIG", config)
    monkeypatch.setattr(module, "runtime_release", lambda *args: release)
    calls = []
    for key in module.RUNTIME_ENV:
        monkeypatch.setenv(key, "hostile-inherited-value")
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: calls.append((args, kw)))
    module.serve._raw_f_()
    args, kw = calls[0]
    assert kw["env"]["VLLM_ALLOW_RUNTIME_LORA_UPDATING"] == "0"
    assert kw["env"]["VLLM_PLUGINS"] == ""
    assert "--enforce-eager" in args and "--no-enable-log-requests" in args
    assert "--no-enable-log-outputs" in args and "--no-enable-prompt-embeds" in args
