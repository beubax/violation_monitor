"""Teacher-forced exact-label scores and validation-only logistic calibration."""
import math
import warnings

from .prompts import encode_pair, validate_max_length


def _finite_scores(scores: list[float]) -> None:
    if any(not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) for value in scores):
        raise ValueError("invalid_scores")


def _sigmoid(value: float) -> float:
    if value >= 0:
        return 1 / (1 + math.exp(-value))
    exponential = math.exp(value)
    return exponential / (1 + exponential)


def score_labels(model, tokenizer, records: list[dict], max_length: int) -> list[dict]:
    """Sum label+EOS conditional log probabilities, then normalize two candidates.

    Different label token counts affect summed likelihoods; no length normalization
    or generated explanation is used. The raw score is the two-candidate log odds.
    """
    validate_max_length(max_length)
    import torch
    results = []
    was_training = model.training
    model.eval()
    try:
        with torch.inference_mode():
            for record in records:
                if not isinstance(record, dict) or not isinstance(record.get("example_id"), str) or not record["example_id"]:
                    raise ValueError("example_id_required")
                # Check both lengths before doing any forward pass for this record.
                candidates = {label: encode_pair(tokenizer, {**record, "label": label}, max_length)
                              for label in ("violation", "no_violation")}
                log_probabilities, token_counts = {}, {}
                for label, encoded in candidates.items():
                    boundary = next(index for index, value in enumerate(encoded["labels"]) if value != -100)
                    ids = torch.tensor([encoded["input_ids"]], dtype=torch.long, device=model.device)
                    mask = torch.ones_like(ids)
                    logits = model(input_ids=ids, attention_mask=mask).logits[0, boundary - 1:-1].float()
                    log_probability = torch.log_softmax(logits, dim=-1).gather(-1, ids[0, boundary:, None]).sum().item()
                    if not math.isfinite(log_probability):
                        raise ValueError("nonfinite_model_score")
                    log_probabilities[label] = log_probability
                    token_counts[label] = len(encoded["input_ids"]) - boundary
                score = log_probabilities["violation"] - log_probabilities["no_violation"]
                results.append({"example_id": record["example_id"], "log_probabilities": log_probabilities,
                                "completion_token_counts": token_counts, "score": score,
                                "probability_violation": _sigmoid(score)})
    finally:
        model.train(was_training)
    return results


def fit_calibration(scores: list[float], labels: list[int]) -> dict:
    """Fit L2 logistic calibration (C=1) on validation-only raw log odds.

    Caller owns split isolation; this function cannot infer split provenance.
    Regularization keeps separable validation fixtures from having an infinite MLE.
    """
    _finite_scores(scores)
    if not scores or len(scores) != len(labels) or any(type(label) is not int or label not in (0, 1) for label in labels):
        raise ValueError("invalid_calibration_data")
    if len(set(labels)) < 2:
        raise ValueError("single_class_calibration")
    from sklearn.exceptions import ConvergenceWarning
    from sklearn.linear_model import LogisticRegression
    with warnings.catch_warnings():
        warnings.simplefilter("error", ConvergenceWarning)
        try:
            fitted = LogisticRegression(C=1.0, solver="lbfgs", max_iter=1000).fit([[value] for value in scores], labels)
        except ConvergenceWarning:
            raise ValueError("calibration_did_not_converge") from None
    parameters = {"slope": float(fitted.coef_[0, 0]), "intercept": float(fitted.intercept_[0]), "clip": 1e-7,
                  "method": "validation_logistic_raw_log_odds_l2_c1"}
    apply_calibration([], parameters)
    return parameters


def apply_calibration(scores: list[float], parameters: dict) -> list[float]:
    _finite_scores(scores)
    if not isinstance(parameters, dict):
        raise ValueError("invalid_calibration_parameters")
    slope, intercept, clip = (parameters.get(name) for name in ("slope", "intercept", "clip"))
    if any(not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value)
           for value in (slope, intercept, clip)) or not 0 < clip < 0.5:
        raise ValueError("invalid_calibration_parameters")
    return [min(1 - clip, max(clip, _sigmoid(slope * score + intercept))) for score in scores]
