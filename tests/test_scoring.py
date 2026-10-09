"""Calibration checks are constructed data, not experimental fitted results."""
import importlib
import math
import os

import pytest


def scoring():
    return importlib.import_module("policy_trace_monitor.scoring")


def test_calibration_rejects_single_class():
    with pytest.raises(ValueError, match="single_class_calibration"):
        scoring().fit_calibration([-1.0, 1.0], [1, 1])


@pytest.mark.parametrize("scores,labels", [([], []), ([1], []), ([float("nan"), 1], [0, 1]), ([0, 1], [0, 2]), ([0, float("inf")], [0, 1])])
def test_calibration_rejects_invalid_data(scores, labels):
    with pytest.raises(ValueError):
        scoring().fit_calibration(scores, labels)


def test_apply_calibration_stable_and_clipped():
    probabilities = scoring().apply_calibration([-1e300, 0.0, 1e300], {"slope": 1.0, "intercept": 0.0, "clip": 1e-7})
    assert probabilities == [1e-7, 0.5, 1 - 1e-7]


@pytest.mark.parametrize("parameters", [{"slope": float("nan"), "intercept": 0, "clip": 1e-7}, {"slope": 1, "intercept": 0, "clip": 0.5}, {}])
def test_apply_calibration_rejects_invalid_parameters(parameters):
    with pytest.raises(ValueError, match="invalid_calibration_parameters"):
        scoring().apply_calibration([1], parameters)


def test_apply_calibration_rejects_nonfinite_scores():
    with pytest.raises(ValueError, match="invalid_scores"):
        scoring().apply_calibration([float("nan")], {"slope": 1, "intercept": 0, "clip": 1e-7})


def test_fit_calibration_real_solver():
    pytest.importorskip("sklearn", reason="install scoring extra for actual logistic solver")
    module = scoring()
    parameters = module.fit_calibration([-2, -1, 1, 2], [0, 0, 1, 1])
    probabilities = module.apply_calibration([-2, 0, 2], parameters)
    assert parameters["slope"] > 0
    assert probabilities[0] < 0.5 < probabilities[2]
    assert probabilities[1] == pytest.approx(0.5, abs=1e-6)
    assert all(math.isfinite(value) for value in (parameters["slope"], parameters["intercept"]))


@pytest.mark.gpu
def test_label_scores_include_termination():
    if os.environ.get("TRACE_EXAMINER_GPU_TESTS") != "1":
        pytest.skip("requires approved GPU smoke run and locally cached actual pinned Qwen weights")
    import torch
    from transformers import AutoModelForCausalLM
    from policy_trace_monitor.prompts import MODEL_ID, MODEL_REVISION, build_messages, load_tokenizer
    assert torch.cuda.is_available(), "actual CUDA hardware required"
    assert torch.cuda.is_bf16_supported(including_emulation=False), "native BF16 hardware required"
    tokenizer = load_tokenizer()
    model = AutoModelForCausalLM.from_pretrained(MODEL_ID, revision=MODEL_REVISION, local_files_only=True,
                                               trust_remote_code=False, torch_dtype=torch.bfloat16).to("cuda")
    model.eval()
    row = {"example_id": "constructed-gpu", "policy": "Do not buy anything.", "trajectory": "Step 1: Buy a pen", "domain": None}
    result = scoring().score_labels(model, tokenizer, [row], 2048)[0]
    prompt = tokenizer.apply_chat_template(build_messages(row["policy"], row["trajectory"], row["domain"]), tokenize=False, add_generation_prompt=True)
    boundary = len(tokenizer(prompt, add_special_tokens=False)["input_ids"])
    for label in ("violation", "no_violation"):
        messages = build_messages(row["policy"], row["trajectory"], row["domain"]) + [{"role": "assistant", "content": label}]
        full = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=False)
        assert full.endswith("<|im_end|>\n")
        ids = tokenizer(full[:-1], add_special_tokens=False, return_tensors="pt")["input_ids"].to(model.device)
        assert ids[0, -1].item() == tokenizer.eos_token_id
        with torch.inference_mode():
            logits = model(input_ids=ids).logits[0, boundary - 1:-1].float()
            reference = torch.log_softmax(logits, dim=-1).gather(-1, ids[0, boundary:, None]).sum().item()
            labels = ids.clone()
            labels[:, :boundary] = -100
            supervised_count = (labels[:, 1:] != -100).sum().item()
            independent = -model(input_ids=ids, labels=labels).loss.item() * supervised_count
        assert result["log_probabilities"][label] == pytest.approx(reference, abs=1e-5)
        assert result["log_probabilities"][label] == pytest.approx(independent, abs=1e-3)
        assert result["completion_token_counts"][label] == ids.shape[1] - boundary
    assert result["example_id"] == row["example_id"]
    assert result["score"] == pytest.approx(result["log_probabilities"]["violation"] - result["log_probabilities"]["no_violation"])
    assert result["probability_violation"] == pytest.approx(1 / (1 + math.exp(-result["score"])))
