"""Numeric summaries only; benchmark timing excludes the HTTP transport."""
import math


def pending_batches(records):
    planned = [(cap, "cold", 1000, 0) for cap in (1, 2, 4)] + [
        (cap, profile, target, repetition)
        for cap in (1, 2, 4) for profile in ("uncached", "burst", "cached", "output_heavy")
        for target in (1000, 4000, 8000, 11000) for repetition in (0, 1)]
    pending = []
    for condition in planned:
        name = "-".join(map(str, condition)) + ".json"
        if name not in records:
            pending.append(condition)
        elif "rows" not in records[name] or records[name]["failed_requests"]:
            raise ValueError("cannot resume failed benchmark measurements")
    return pending


def validate_condition(sequence_limit: int, input_tokens: int) -> None:
    if type(sequence_limit) is not int or sequence_limit not in (1, 2, 4):
        raise ValueError("sequence limit must be 1, 2, or 4")
    if type(input_tokens) is not int or not 0 < input_tokens <= 11264:
        raise ValueError("input plus 4096 output tokens must fit 15360")


def summarize_batch(rows: list[dict], elapsed_seconds: float) -> dict:
    if not math.isfinite(elapsed_seconds) or elapsed_seconds <= 0:
        raise ValueError("batch interval must be finite and positive")
    if any(type(row["output_tokens"]) is not int or row["output_tokens"] < 0 for row in rows):
        raise ValueError("output token counts must be nonnegative integers")
    successful = [row for row in rows if row["finish_reason"] == "stop" and row["schema_valid"] is True]
    return {
        "batch_seconds": elapsed_seconds,
        "successful_requests": len(successful),
        "failed_requests": len(rows) - len(successful),
        "generated_output_tokens": sum(row["output_tokens"] for row in rows),
        "successful_output_tokens_per_second": sum(row["output_tokens"] for row in successful) / elapsed_seconds,
    }
