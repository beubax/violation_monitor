import math

import pytest

from policy_trace_monitor.benchmark import summarize_batch, validate_condition


def test_condition_bounds():
    validate_condition(4, 11264)
    for cap, tokens in [(8, 1000), (1, 11265), (True, 1000), (2, -1)]:
        with pytest.raises(ValueError):
            validate_condition(cap, tokens)


def test_shared_batch_interval_and_failures():
    rows = [dict(output_tokens=100, finish_reason="stop", schema_valid=True),
            dict(output_tokens=50, finish_reason="length", schema_valid=False)]
    result = summarize_batch(rows, 2)
    assert result["successful_output_tokens_per_second"] == 50
    assert result["successful_requests"] == 1
    assert result["failed_requests"] == 1
    assert result["generated_output_tokens"] == 150


@pytest.mark.parametrize("elapsed", [0, -1, math.inf, math.nan])
def test_invalid_interval(elapsed):
    with pytest.raises(ValueError):
        summarize_batch([], elapsed)


def test_pending_batches_skip_successful_records_only():
    from policy_trace_monitor.benchmark import pending_batches
    records = {"2-cold-1000-0.json": {"rows": [], "failed_requests": 0}}
    pending = pending_batches(records)
    assert len(pending) == 98
    assert (2, "cold", 1000, 0) not in pending
    assert (4, "burst", 11000, 1) in pending
    records["2-cold-1000-0.json"]["failed_requests"] = 1
    with pytest.raises(ValueError):
        pending_batches(records)
