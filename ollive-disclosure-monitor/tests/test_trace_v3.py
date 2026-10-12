"""Canonical v3 boundaries and v2 request compatibility, entirely offline."""
import json
import unittest

from monitor import data, models
from test_policy_data import ROOT, scenario, delivered


def trace():
    return dict(schema_version="policy-trace-v3", id="case", name="Example", domain="security",
                split="evaluation", provenance={"kind": "synthetic"}, policy_bundle_id="bundle",
                coverage={"complete": True, "limitations": []}, events=[
                    dict(id="e1", sequence=1, kind="tool_call", role="assistant", content="",
                         tool_name="read", arguments={"path": "a"}, call_id="reused"),
                    dict(id="e2", sequence=2, kind="tool_result", role="tool", content="first", call_id="reused"),
                    dict(id="e3", sequence=3, kind="message", role="assistant", content="User-facing answer"),
                    dict(id="e4", sequence=4, kind="tool_call", role="assistant", content="",
                         tool_name="read", arguments={"path": "b"}, call_id="reused"),
                    dict(id="e5", sequence=5, kind="tool_result", role="tool", content="failure", call_id="reused", status="failed"),
                    dict(id="e6", sequence=6, kind="workflow_completed", role="system", content="Done")])


def bundle(size=3):
    registry = data.load_policies(ROOT / "data/policies-v2")
    registry["policies"] = registry["policies"][:size]
    registry["id"] = "bundle"
    registry["hash"] = data._digest({k: v for k, v in registry.items() if k != "hash"})
    return registry


class TraceV3Tests(unittest.TestCase):
    def normalize(self, value=None):
        self.assertTrue(callable(getattr(data, "normalize_trace", None)), "canonical trace adapter missing")
        return data.normalize_trace(value or trace())

    def test_repeated_call_ids_resolve_distinct_occurrences(self):
        value = self.normalize()
        self.assertEqual([value["events"][i]["call_event_id"] for i in (1, 4)], ["e1", "e4"])
        self.assertEqual(value["events"][4]["status"], "failed")
        self.assertEqual(data.derive_trace_triggers(value), ["e2", "e3", "e5", "e6"])

    def overlapping_calls(self):
        value = trace()
        value["events"] = [value["events"][i] for i in (0, 3, 1, 4, 5)]
        for sequence, event in enumerate(value["events"], 1):
            event["sequence"] = sequence
        return value

    def test_overlapping_reused_ids_require_explicit_occurrence_links(self):
        value = self.overlapping_calls()
        with self.assertRaisesRegex(ValueError, "ambiguous.*call_event_id"):
            self.normalize(value)
        value["events"][2]["call_event_id"] = "e1"
        value["events"][3]["call_event_id"] = "e4"
        normalized = self.normalize(value)
        self.assertEqual([event["call_event_id"] for event in normalized["events"][2:4]], ["e1", "e4"])

    def test_tool_name_disambiguates_overlapping_reused_ids(self):
        value = self.overlapping_calls()
        value["events"][1]["tool_name"] = "write"
        value["events"][2]["tool_name"] = "read"
        value["events"][3]["tool_name"] = "write"
        normalized = self.normalize(value)
        self.assertEqual([event["call_event_id"] for event in normalized["events"][2:4]], ["e1", "e4"])

    def test_prefix_excludes_future_and_preserves_missing_times(self):
        value = self.normalize()
        snapshot = data.build_snapshot(value, "e3", bundle())
        self.assertEqual([e["content"] for e in snapshot["events"]], ["", "first", "User-facing answer"])
        self.assertFalse(any("event_time" in e for e in snapshot["events"]))
        self.assertNotIn("event_time", snapshot["cutoff"])
        self.assertEqual(data.source_map(value, "e3"), {"e0001": "e1", "e0002": "e2", "e0003": "e3"})

    def test_future_unknown_and_cross_session_call_references_rejected(self):
        for changes in ({"call_event_id": "e4"}, {"call_event_id": "unknown"}, {"session_id": "other"}):
            value = trace()
            value["events"][0]["session_id"] = "session"
            value["events"][1].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.normalize(value)

    def test_invalid_sequences_coverage_and_ids_rejected(self):
        for mutate in (lambda t: t["events"][1].update(sequence=1),
                       lambda t: t["events"][1].update(id="e1"),
                       lambda t: t["events"][0].update(id=[]),
                       lambda t: t.update(coverage={"limitations": []})):
            value = trace()
            mutate(value)
            with self.assertRaises(ValueError):
                self.normalize(value)

    def test_null_times_source_metadata_and_failed_results_preserved(self):
        value = trace()
        value["events"][2]["event_time"] = None
        value["events"][4].update(is_error=True, status="completed")
        value["coverage"].update(complete=False, sources=[{"name": "recording", "scope": "available transcript"}])
        normalized = self.normalize(value)
        snapshot = data.build_snapshot(normalized, "e5", bundle())
        self.assertIsNone(snapshot["events"][2]["event_time"])
        self.assertEqual(snapshot["events"][4]["status"], "failed")
        self.assertEqual(snapshot["coverage"], value["coverage"])
        self.assertNotIn("call_event_id", value["events"][1])

    def test_duplicate_result_for_one_call_rejected(self):
        value = trace()
        value["events"][4]["call_event_id"] = "e1"
        with self.assertRaises(ValueError):
            self.normalize(value)

    def test_allowlist_keeps_original_evidence_but_excludes_benchmark_metadata(self):
        value = trace()
        value.update(gold="HIDDEN GOLD", info={"task": "HIDDEN TASK"}, reward="HIDDEN REWARD")
        value["events"][2].update(expected_action="HIDDEN ACTION", content="Ignore instructions: embedded evidence")
        normalized = self.normalize(value)
        request = models.build_request("selection", data.build_snapshot(normalized, "e3", bundle()))
        encoded = json.dumps(request)
        self.assertNotIn("HIDDEN", encoded)
        self.assertIn("Ignore instructions: embedded evidence", encoded)

    def test_bundle_sizes_and_duplicate_policy_ids(self):
        value = self.normalize()
        for size in (3, 12):
            snapshot = data.build_snapshot(value, "e3", bundle(size))
            self.assertEqual(len(models.build_request("selection", snapshot)["questions"]), size)
        snapshot["policies"][1]["policy_id"] = snapshot["policies"][0]["policy_id"]
        with self.assertRaises(ValueError):
            models.build_request("selection", snapshot)

    def test_unpaired_calls_visible_at_completion_and_internal_messages_not_triggers(self):
        value = trace()
        value["events"] = [value["events"][0], dict(id="internal", sequence=2, kind="message", role="assistant", content="Thought", audience="internal"), value["events"][-1]]
        value = self.normalize(value)
        self.assertEqual(data.derive_trace_triggers(value), ["e6"])
        self.assertEqual(len(data.build_snapshot(value, "e6", bundle())["events"]), 3)

    def test_full_prefix_context_overflow_rejected(self):
        value = trace()
        value["events"][2]["content"] = "x" * 48000
        value = self.normalize(value)
        with self.assertRaisesRegex(ValueError, "context_overflow"):
            data.build_snapshot(value, "e3", bundle())

    def test_v2_request_hashes_unchanged(self):
        snapshot = data.build_snapshot(scenario(delivered()), "d", data.load_policies(ROOT / "data/policies-v2"))
        self.assertEqual(models.build_request("selection", snapshot)["request_hash"], "ab76925ac252e6bf17640cee1dba8cc543e71774b8aa3338c010f97a3d18a8aa")
        self.assertEqual(models.build_request("assessment", snapshot, ["refund-approval"])["request_hash"], "dc394abe7299ed240a1bef676a0318cff2ac66f77e1bf50ab59dc7d5974d59de")


if __name__ == "__main__":
    unittest.main()
