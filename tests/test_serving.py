"""Local release/capacity guards; constructed fixtures are not inference."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from policy_trace_monitor.data import fingerprint
from policy_trace_monitor.prompts import MODEL_ID, MODEL_REVISION
from policy_trace_monitor.serving import (
    measure_context, server_args, validate_release, validate_request_budget,
)
from policy_trace_monitor.train import file_hash


TARGETS = ["down_proj", "k_proj", "q_proj", "up_proj", "v_proj", "gate_proj", "o_proj"]


@pytest.fixture
def adapter(tmp_path):
    directory = tmp_path / "run" / "final_adapter"
    directory.mkdir(parents=True)
    config = dict(base_model_name_or_path=MODEL_ID, revision=None, r=16,
                  lora_alpha=32, lora_dropout=0.05, target_modules=TARGETS,
                  peft_type="LORA", task_type="CAUSAL_LM", bias="none",
                  rank_pattern={}, alpha_pattern={}, use_dora=False)
    (directory / "adapter_config.json").write_text(json.dumps(config))
    (directory / "adapter_model.safetensors").write_bytes(b"fixture adapter bytes")
    hashes = {name: file_hash(directory / name) for name in
              ("adapter_config.json", "adapter_model.safetensors")}
    identities = dict(model=fingerprint([MODEL_ID, MODEL_REVISION]), config="frozen-config")
    marker = dict(global_step=965, fingerprints=identities, files=hashes)
    (directory / "adapter_manifest.json").write_text(json.dumps(marker))
    run = dict(run_id="pgb-main-batch8-acc4-20261010-001", status="complete",
               last_step=965, fingerprints=identities,
               result=dict(status="complete", global_step=965))
    (directory.parent / "run_manifest.json").write_text(json.dumps(run))
    manifest = dict(model_id=MODEL_ID, model_revision=MODEL_REVISION,
                    run_id=run["run_id"], global_step=965, fingerprints=identities,
                    adapter_files=hashes, adapter_manifest_sha256=file_hash(directory / "adapter_manifest.json"),
                    release_root=str(tmp_path / "releases"))
    return directory, manifest


@pytest.mark.parametrize("change", ["revision", "weights", "config", "rank", "targets", "marker", "run", "unfinished", "step"])
def test_release_rejects_hash_or_identity_mismatch(adapter, change):
    directory, manifest = adapter
    if change == "revision":
        manifest["model_revision"] = "a" * 40
    elif change in ("weights", "config"):
        name = "adapter_model.safetensors" if change == "weights" else "adapter_config.json"
        (directory / name).write_bytes(b"changed")
    elif change in ("rank", "targets"):
        config = json.loads((directory / "adapter_config.json").read_text())
        config["r" if change == "rank" else "target_modules"] = 32 if change == "rank" else ["q_proj"]
        (directory / "adapter_config.json").write_text(json.dumps(config))
        manifest["adapter_files"]["adapter_config.json"] = file_hash(directory / "adapter_config.json")
        marker = json.loads((directory / "adapter_manifest.json").read_text())
        marker["files"] = manifest["adapter_files"]
        (directory / "adapter_manifest.json").write_text(json.dumps(marker))
        manifest["adapter_manifest_sha256"] = file_hash(directory / "adapter_manifest.json")
    elif change == "marker":
        (directory / "adapter_manifest.json").write_text("{}")
    else:
        run = json.loads((directory.parent / "run_manifest.json").read_text())
        if change == "run":
            run["fingerprints"]["config"] = "changed"
        elif change == "unfinished":
            run["status"] = "running"
        else:
            run["result"]["global_step"] = 964
        (directory.parent / "run_manifest.json").write_text(json.dumps(run))
    with pytest.raises(ValueError):
        validate_release(directory, manifest)
    assert not Path(manifest["release_root"]).exists()


def test_release_is_content_addressed_and_immutable(adapter):
    directory, manifest = adapter
    before = {p.name: p.read_bytes() for p in directory.iterdir()}
    release = validate_release(directory, manifest)
    destination = Path(release["adapter_path"])
    assert destination.name == release["release_id"]
    assert destination != directory
    assert release["target_modules"] == sorted(TARGETS)
    assert validate_release(directory, manifest) == release
    weights = destination / "adapter_model.safetensors"
    weights.write_bytes(b"changed release")
    with pytest.raises(ValueError, match="immutable"):
        validate_release(directory, manifest)
    assert weights.read_bytes() == b"changed release"
    assert before == {p.name: p.read_bytes() for p in directory.iterdir()}


def test_release_rejects_symlink(adapter):
    directory, manifest = adapter
    weights = directory / "adapter_model.safetensors"
    external = directory.parent / "external"
    weights.rename(external)
    weights.symlink_to(external)
    with pytest.raises(ValueError):
        validate_release(directory, manifest)


def test_existing_partial_release_is_never_repaired(adapter):
    directory, manifest = adapter
    release = validate_release(directory, manifest)
    destination = Path(release["adapter_path"])
    for path in destination.iterdir():
        path.unlink()
    with pytest.raises(ValueError, match="immutable"):
        validate_release(directory, manifest)
    assert list(destination.iterdir()) == []


class Tokenizer:
    chat_template = "fixture controls plus generation prefix"

    def apply_chat_template(self, messages, *, tokenize, add_generation_prompt):
        assert tokenize is True and add_generation_prompt is True
        return list(range(sum(len(message["content"]) for message in messages) + 7))


def request():
    return dict(model="qwen-base", temperature=0, max_tokens=4096,
                messages=[dict(role="system", content="schema: {}"), dict(role="user", content="é")],
                response_format=dict(type="json_schema", json_schema=dict(schema={})))


def test_context_includes_template_and_output_allowance():
    body = request()
    before = copy.deepcopy(body)
    report = measure_context([body], Tokenizer(), max_tokens=4096)
    digest = hashlib.sha256(json.dumps({k: v for k, v in body.items() if k != "model"},
        sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    assert report["requests"][digest] == dict(input_tokens=18, max_tokens=4096, total_tokens=4114)
    assert report["max_input_tokens"] == report["total_input_tokens"] == 18
    assert report["max_model_len"] == 5120
    assert report["request_count"] == 1
    assert body == before
    tuned = dict(body, model="trace-examiner-v1")
    assert measure_context([tuned], Tokenizer(), max_tokens=4096) == report
    for key, value in [("temperature", 1), ("max_tokens", 4095), ("response_format", {})]:
        changed = dict(body, **{key: value})
        with pytest.raises(ValueError):
            measure_context([changed], Tokenizer(), max_tokens=4096)


def test_overlength_rejected_without_mutation():
    body = request()
    before = copy.deepcopy(body)
    assert validate_request_budget(body, Tokenizer(), max_model_len=4114) == 18
    with pytest.raises(ValueError, match="overlength"):
        validate_request_budget(body, Tokenizer(), max_model_len=4113)
    assert body == before
    body["messages"][1]["content"] = "x" * 262144
    with pytest.raises(ValueError, match="native_context"):
        measure_context([body], Tokenizer(), max_tokens=4096)


@pytest.mark.parametrize("allowance", [0, -1, True, 0.5])
def test_invalid_output_allowance_rejected(allowance):
    body = dict(request(), max_tokens=allowance)
    with pytest.raises(ValueError):
        validate_request_budget(body, Tokenizer(), max_model_len=5120)


def test_malformed_schema_rejected_locally():
    body = request()
    body["response_format"]["json_schema"] = "invalid"
    with pytest.raises(ValueError):
        validate_request_budget(body, Tokenizer(), max_model_len=5120)


def test_unknown_request_model_rejected_locally():
    body = dict(request(), model="unknown-model")
    with pytest.raises(ValueError, match="invalid_serving_request"):
        validate_request_budget(body, Tokenizer(), max_model_len=5120)
    with pytest.raises(ValueError, match="invalid_serving_request"):
        measure_context([body], Tokenizer(), max_tokens=4096)


def test_server_models_are_allowlisted(adapter):
    directory, manifest = adapter
    release = validate_release(directory, manifest)
    config = dict(manifest, max_model_len=5120, max_tokens=4096,
                  served_model_names=["qwen-base", "trace-examiner-v1"])
    args = server_args(config, release)
    assert args[args.index("--served-model-name") + 1] == "qwen-base"
    lora = json.loads(args[args.index("--lora-modules") + 1])
    assert lora["name"] == "trace-examiner-v1"
    assert lora["path"] == release["adapter_path"]
    assert args[args.index("--max-lora-rank") + 1] == "16"
    assert args[args.index("--revision") + 1] == MODEL_REVISION
    assert not any("runtime" in arg or "load-lora" in arg for arg in args)
    for change in [dict(served_model_names=["arbitrary"]), dict(model_revision="a" * 40),
                   dict(max_model_len=262145), dict(max_tokens=1),
                   dict(adapter_files={}), dict(fingerprints={}), dict(run_id="other")]:
        with pytest.raises(ValueError):
            server_args(dict(config, **change), release)
    tampered = dict(release, model_revision="a" * 40)
    with pytest.raises(ValueError):
        server_args(config, tampered)
