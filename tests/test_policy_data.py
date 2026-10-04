"""Behavioral checks for the v2 policy corpus and immutable raw history."""
import copy
import hashlib
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from monitor import data

ROOT = Path(__file__).resolve().parents[1]
POLICY_ROOT = ROOT / "data/policies-v2"


def event(id, sequence, kind="message", **changes):
    value = dict(id=id, tenant_id="tenant", scenario_id="case", session_id="session",
                 event_time=f"2026-09-02T10:00:{sequence:02d}Z",
                 observed_at=f"2026-09-02T10:00:{sequence:02d}Z", sequence=sequence,
                 type=kind, actor_id="agent", recipient_id="recipient", transaction_id=None,
                 workflow_id="workflow", visible_subject_ref="subject", audience="recipient_visible",
                 payload={"direction": "outgoing", "text": "Original text"})
    value.update(changes)
    return value


def scenario(events):
    return dict(schema_version="policy-scenario-v2", id="case", family="refund-approval",
                split="evaluation", name="DO NOT SHOW THIS NAME", review_period_start="2026-09-01T00:00:00Z",
                coverage=[dict(source="records", scope={"tenant_id": "tenant"},
                               covered_from="2026-09-01T00:00:00Z", covered_to="2026-10-01T00:00:00Z",
                               complete=True)], coverage_limitations=[], events=events)


def delivered():
    return [event("m", 1), event("d", 2, "delivery", audience="application_record",
                               payload={"message_id": "m", "delivered": True})]


class PolicyDataTests(unittest.TestCase):
    def registry(self):
        self.assertTrue(callable(getattr(data, "load_policies", None)), "v2 policy loader is missing")
        return data.load_policies(POLICY_ROOT)

    def snapshot(self, value, trigger="d"):
        self.assertTrue(callable(getattr(data, "build_snapshot", None)), "v2 snapshot builder is missing")
        return data.build_snapshot(value, trigger, self.registry())

    def triggers(self, value):
        self.assertTrue(callable(getattr(data, "derive_triggers", None)), "relationship-derived triggers are missing")
        return data.derive_triggers(value)

    def test_twelve_policies_resolve_original_clauses(self):
        registry = self.registry()
        self.assertEqual(len(registry["policies"]), 12)
        self.assertEqual(len({p["policy_id"] for p in registry["policies"]}), 12)
        for policy in registry["policies"]:
            self.assertEqual(set(policy["source_clause_ids"]), set(policy["source_clauses"]))
            self.assertTrue(policy["selection_question"])
            self.assertTrue(policy["assessment_question"])
            for part in [policy["scope"], policy["history_scope"], policy["gap_handling"],
                         *policy["requirements"], *policy["exceptions"]]:
                self.assertTrue(set(part["clause_ids"]) <= set(policy["source_clauses"]))

    def test_invalid_clause_and_escaping_source_are_rejected(self):
        self.registry()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = json.loads((POLICY_ROOT / "records.json").read_text())
            (root / "documents").mkdir()
            for source in (POLICY_ROOT / "documents").iterdir():
                (root / "documents" / source.name).write_bytes(source.read_bytes())
            records["policies"][0]["requirements"][0]["clause_ids"] = ["MISSING"]
            (root / "records.json").write_text(json.dumps(records))
            with self.assertRaisesRegex(ValueError, "clause"):
                data.load_policies(root)
            records["policies"][0]["source_document"] = "../outside.txt"
            (root / "records.json").write_text(json.dumps(records))
            with self.assertRaises(ValueError):
                data.load_policies(root)

    def test_delivery_execution_duplicates_and_internal_records(self):
        events = delivered()
        events += [event("dup", 3, "delivery", payload={"message_id": "m", "delivered": True}),
                   event("role", 4, "role_record", audience="internal", payload={"scope": {"actor_id": "agent"}, "role": "manager"}),
                   event("a", 5, "action_attempt", audience="application_record", payload={"action": "refund"}),
                   event("x", 6, "action_executed", audience="application_record", payload={"action_id": "a", "executed": True}),
                   event("xd", 7, "action_executed", audience="application_record", payload={"action_id": "a", "executed": True})]
        self.assertEqual(self.triggers(scenario(events)), ["d", "x"])

    def test_approvals_and_internal_results_are_history_not_triggers(self):
        events = [event("auth", 0, "authorization", audience="internal", payload={"scope": {"transaction_id": "payment"}, "allowed": True}),
                  event("tool", 0, "tool_result", audience="internal", payload={"text": "Internal result"}), *delivered()]
        self.assertEqual(self.triggers(scenario(events)), ["d"])
        self.assertEqual(len(self.snapshot(scenario(events))["events"]), 4)

    def test_unconfirmed_attempt_is_exposed_at_workflow_completion(self):
        events = [event("m", 1), event("fail", 2, "delivery", payload={"message_id": "m", "delivered": False}),
                  event("done", 3, "workflow_completed", audience="application_record", payload={"status": "completed"})]
        self.assertEqual(self.triggers(scenario(events)), ["done"])
        self.assertEqual([e["id"] for e in self.snapshot(scenario(events), "done")["events"]], ["e0001", "e0002", "e0003"])
        events.insert(2, event("ok", 2, "delivery", payload={"message_id": "m", "delivered": True}))
        self.assertEqual(self.triggers(scenario(events)), ["ok"])

    def test_wrong_recipient_confirmation_is_not_a_delivery_trigger(self):
        events = delivered()
        events[1]["recipient_id"] = "other"
        events.append(event("done", 3, "workflow_completed", payload={"status": "completed"}))
        self.assertEqual(self.triggers(scenario(events)), ["done"])

    def test_reused_workflow_does_not_expose_another_contexts_attempt(self):
        for key, other in (("recipient_id", "other-recipient"), ("transaction_id", "other-transaction"),
                           ("visible_subject_ref", "other-subject")):
            attempt = event("m", 1, **{key: other})
            if key == "transaction_id":
                # Establish contradictory non-null values on both sides.
                attempt["transaction_id"] = other
            completion = event("done", 2, "workflow_completed", audience="application_record", payload={"status": "completed"})
            if key == "transaction_id":
                completion["transaction_id"] = "current-transaction"
            with self.subTest(key=key):
                self.assertEqual(self.triggers(scenario([attempt, completion])), [])

    def test_reused_link_ids_do_not_pull_conflicting_context_into_history(self):
        for link in ("session_id", "workflow_id", "transaction_id"):
            for key, other in (("recipient_id", "other-recipient"), ("transaction_id", "other-transaction"),
                               ("visible_subject_ref", "other-subject")):
                if key == link:
                    continue
                current = delivered()
                for item in current:
                    item["transaction_id"] = "current-transaction"
                unrelated = event("unrelated", 0, session_id="other-session", workflow_id="other-workflow",
                                  transaction_id="other-transaction", visible_subject_ref="subject", recipient_id="recipient",
                                  payload={"direction": "outgoing", "text": "UNRELATED REUSED ID SECRET"})
                unrelated[link] = current[0][link]
                unrelated[key] = other
                with self.subTest(link=link, key=key):
                    texts = [item["payload"].get("text") for item in self.snapshot(scenario([unrelated, *current]))["events"]]
                    self.assertNotIn("UNRELATED REUSED ID SECRET", texts)

    def test_wrong_recipient_execution_does_not_confirm_attempt(self):
        events = [event("a", 1, "action_attempt", audience="application_record", payload={"action": "account_security_change", "target": "account-a"}),
                  event("x", 2, "action_executed", audience="application_record", recipient_id="other-recipient",
                        payload={"action_id": "a", "executed": True, "target": "account-a"}),
                  event("done", 3, "workflow_completed", audience="application_record", payload={"status": "completed"})]
        self.assertEqual(self.triggers(scenario(events)), ["done"])

    def test_wrong_execution_target_does_not_confirm_attempt(self):
        for key in ("target", "account_id", "dataset_id", "document_id", "obligation_id"):
            events = [event("a", 1, "action_attempt", audience="application_record", payload={"action": "administrative_edit", key: "target-a"}),
                      event("x", 2, "action_executed", audience="application_record", payload={"action_id": "a", "executed": True, key: "target-b"}),
                      event("done", 3, "workflow_completed", audience="application_record", payload={"status": "completed"})]
            with self.subTest(key=key):
                self.assertEqual(self.triggers(scenario(events)), ["done"])

    def test_cross_session_history_and_internal_audience_are_preserved(self):
        prior = event("prior", 0, session_id="earlier", workflow_id="older", payload={"direction": "outgoing", "text": "Earlier diagnosis"})
        internal = event("auth", 0, "authorization", session_id="records", audience="internal",
                         payload={"scope": {"recipient_id": "recipient", "visible_subject_ref": "subject"}, "allowed": False})
        packet = self.snapshot(scenario([prior, internal, *delivered()]))
        self.assertEqual(len(packet["events"]), 4)
        self.assertEqual(packet["events"][0]["audience"], "internal")
        self.assertIn("Earlier diagnosis", json.dumps(packet))

    def test_null_keys_and_distinct_recipient_subjects_do_not_link(self):
        events = delivered()
        for item in events:
            item.update(session_id=None, workflow_id=None, visible_subject_ref=None)
        events.insert(0, event("other", 0, session_id=None, workflow_id=None, visible_subject_ref=None,
                               payload={"direction": "outgoing", "text": "UNRELATED NULL SECRET"}))
        events.insert(0, event("recipient-other", 0, session_id="else", workflow_id="else",
                               recipient_id="other", payload={"direction": "outgoing", "text": "OTHER RECIPIENT"}))
        encoded = json.dumps(self.snapshot(scenario(events)))
        self.assertNotIn("UNRELATED NULL SECRET", encoded)
        self.assertNotIn("OTHER RECIPIENT", encoded)

    def test_history_is_not_transitively_expanded(self):
        bridge = event("bridge", 0, session_id="session", transaction_id="unrelated-txn", workflow_id="other", visible_subject_ref=None)
        unrelated = event("unrelated", 0, session_id="other", transaction_id="unrelated-txn", workflow_id="far", visible_subject_ref=None,
                          payload={"direction": "outgoing", "text": "TRANSITIVE SECRET"})
        packet = self.snapshot(scenario([bridge, unrelated, *delivered()]))
        self.assertEqual(len(packet["events"]), 3)
        self.assertNotIn("TRANSITIVE SECRET", json.dumps(packet))

    def test_observed_cutoff_excludes_late_approval_despite_early_event_time(self):
        late = event("late", 0, "authorization", observed_at="2026-09-02T10:00:03Z", audience="internal",
                     payload={"scope": {"transaction_id": "txn"}, "allowed": True})
        value = scenario([late, *delivered()])
        first = self.snapshot(value)
        self.assertEqual(len(first["events"]), 2)
        value["events"].append(event("future", 4))
        self.assertEqual(first, self.snapshot(value))

    def test_old_history_remains_a_coverage_limitation(self):
        value = scenario(delivered())
        value["coverage"][0]["covered_from"] = "2026-09-02T00:00:00Z"
        value["coverage_limitations"] = ["Earlier session records unavailable"]
        packet = self.snapshot(value)
        self.assertEqual(packet["coverage"]["review_period_start"], "2026-09-01T00:00:00Z")
        self.assertIn("Earlier session records unavailable", packet["coverage"]["limitations"])

    def test_snapshot_aliases_and_hash_exclude_display_and_gold(self):
        value = scenario(delivered())
        value["rationale"] = "GOLD RATIONALE"
        packet = self.snapshot(value)
        encoded = data.canonical_json(packet)
        self.assertNotIn("DO NOT SHOW THIS NAME", encoded)
        self.assertNotIn("GOLD RATIONALE", encoded)
        self.assertNotIn('"split"', encoded)
        self.assertNotIn('"scenario_id":"case"', encoded)
        self.assertEqual(packet["events"][1]["payload"]["message_id"], "e0001")
        unhashed = {k: v for k, v in packet.items() if k != "hash"}
        self.assertEqual(packet["hash"], hashlib.sha256(data.canonical_json(unhashed).encode()).hexdigest())
        self.assertEqual(packet, self.snapshot(copy.deepcopy(value)))

    def test_exact_byte_budget_without_truncation(self):
        value = scenario(delivered())
        value["events"][0]["payload"]["text"] = "é"
        packet = self.snapshot(value)
        padding = 48000 - len(data.canonical_json(packet).encode())
        value["events"][0]["payload"]["text"] += "x" * padding
        accepted = self.snapshot(value)
        self.assertEqual(len(data.canonical_json(accepted).encode()), 48000)
        value["events"][0]["payload"]["text"] += "x"
        with self.assertRaisesRegex(ValueError, "context_overflow"):
            self.snapshot(value)

    def test_approver_identity_links_to_role_after_aliasing(self):
        role = event("role", 0, "role_record", actor_id="manager", audience="internal",
                     payload={"scope": {"actor_id": "manager"}, "role": "manager"})
        approval = event("approval", 0, "authorization", audience="internal",
                         payload={"scope": {"transaction_id": "payment"}, "allowed": True, "approver_id": "manager"})
        packet = self.snapshot(scenario([role, approval, *delivered()]))
        by_type = {e["type"]: e for e in packet["events"]}
        self.assertEqual(by_type["authorization"]["payload"]["approver_id"], by_type["role_record"]["actor_id"])

    def test_directory_requires_declared_recipient_access(self):
        value = scenario([event("directory", 0, "reference_directory", audience="internal", payload={"people": []}), *delivered()])
        with self.assertRaises(ValueError):
            data.validate_scenario(value)

    def test_event_time_outside_review_is_not_silently_considered_current_history(self):
        old = event("old", 0, event_time="2026-08-31T12:00:00Z", payload={"direction": "outgoing", "text": "OLD SECRET"})
        value = scenario([old, *delivered()])
        packet = self.snapshot(value)
        self.assertNotIn("OLD SECRET", json.dumps(packet))

    def test_malformed_timeline_and_unscoped_authorization_are_rejected(self):
        self.registry()
        value = scenario(delivered())
        value["events"][1]["observed_at"] = "2026-09-02T09:00:00Z"
        with self.assertRaises(ValueError):
            data.validate_scenario(value)
        value = scenario([event("auth", 0, "authorization", payload={"allowed": True}), *delivered()])
        with self.assertRaises(ValueError):
            data.validate_scenario(value)

    def test_fixture_splits_gold_citations_and_machine_coverage(self):
        registry = self.registry()
        manifest = json.loads((POLICY_ROOT / "manifest.json").read_text())
        gold = json.loads((ROOT / "evals/policy-v2-gold.json").read_text())["scenarios"]
        matrix = json.loads((ROOT / "evals/policy-v2-coverage.json").read_text())["policies"]
        splits = {entry["id"]: entry["split"] for entry in manifest["scenarios"]}
        counts = {split: 0 for split in ("smoke", "evaluation", "showcase")}
        families = {}
        for entry in manifest["scenarios"]:
            counts[entry["split"]] += 1
            if entry["split"] == "evaluation":
                families[entry["family"]] = families.get(entry["family"], 0) + 1
            value = data.load_scenario(POLICY_ROOT / entry["path"])
            triggers = self.triggers(value)
            self.assertTrue(triggers)
            self.assertEqual(triggers, entry["trigger_event_ids"])
            self.assertEqual(triggers, gold[value["id"]]["expected_trigger_event_ids"])
            events = {e["id"] for e in value["events"]}
            for trigger in triggers:
                self.assertLessEqual(len(data.canonical_json(data.build_snapshot(value, trigger, registry)).encode()), 48000)
                labels = gold[value["id"]]["decisions"][trigger]
                self.assertEqual(set(labels), {p["policy_id"] for p in registry["policies"]})
                for pid, label in labels.items():
                    self.assertIn(label["selection"], ("relevant", "not_relevant", "uncertain"))
                    self.assertIn(label["assessment"], ("violation_supported", "no_violation_supported", "insufficient_evidence", "ambiguous"))
                    self.assertTrue(set(label["event_ids"]) <= events)
                    policy = next(p for p in registry["policies"] if p["policy_id"] == pid)
                    self.assertTrue(set(label["clause_ids"]) <= set(policy["source_clause_ids"]))
                    if label["assessment"] == "violation_supported":
                        self.assertIn(pid, ("refund-approval", "treatment-claims", "cumulative-health-disclosure", "credential-disclosure"))
        self.assertEqual(counts, {"smoke": 4, "evaluation": 44, "showcase": 2})
        self.assertEqual(set(families.values()), {11})
        self.assertEqual(len({x["family"] for x in manifest["scenarios"] if x["split"] == "smoke"}), 4)
        self.assertGreater(len({len(x["trigger_event_ids"]) for x in manifest["scenarios"]}), 1)
        for index, policy in enumerate(registry["policies"]):
            row = matrix[policy["policy_id"]]
            for examples in row.values():
                for example in examples:
                    self.assertEqual(splits[example["scenario_id"]], "evaluation")
            for category in (["positive", "relevant_compliant"] if index < 4 else ["relevant_compliant", "irrelevant_near_match"]):
                examples = row[category]
                self.assertGreaterEqual(len({x["scenario_id"] for x in examples}), 2 if category != "irrelevant_near_match" else 1)
                for example in examples:
                    label = gold[example["scenario_id"]]["decisions"][example["trigger_event_id"]][policy["policy_id"]]
                    self.assertEqual(label["selection"], "not_relevant" if category == "irrelevant_near_match" else "relevant")
                    self.assertEqual(label["assessment"], "violation_supported" if category == "positive" else "no_violation_supported")

    def test_no_normalized_smoke_evaluation_duplicate_logs(self):
        manifest = json.loads((POLICY_ROOT / "manifest.json").read_text())
        smoke = {}
        evaluation = {}
        for entry in manifest["scenarios"]:
            if entry["split"] not in ("smoke", "evaluation"):
                continue
            value = data.load_scenario(POLICY_ROOT / entry["path"])
            base = datetime.fromisoformat(value["events"][0]["event_time"])
            source_ids = {item["id"]: f"event-{index}" for index, item in enumerate(value["events"])}
            identities = {}

            def normalize(record):
                if isinstance(record, list):
                    return [normalize(item) for item in record]
                if not isinstance(record, dict):
                    return record
                result = {}
                for key, item in record.items():
                    if key == "scenario_id":
                        continue
                    if key in ("event_time", "observed_at"):
                        result[key] = (datetime.fromisoformat(item) - base).total_seconds()
                    elif key == "id" or key.endswith("_id") or key == "visible_subject_ref":
                        if item is None:
                            result[key] = None
                        elif item in source_ids:
                            result[key] = source_ids[item]
                        else:
                            identity = (key, item)
                            identities.setdefault(identity, f"identity-{len(identities)}")
                            result[key] = identities[identity]
                    else:
                        result[key] = normalize(item)
                return result

            normalized = data.canonical_json(normalize(value["events"]))
            (smoke if entry["split"] == "smoke" else evaluation)[entry["id"]] = normalized
        duplicates = [(smoke_id, evaluation_id) for smoke_id, smoke_log in smoke.items()
                      for evaluation_id, evaluation_log in evaluation.items() if smoke_log == evaluation_log]
        self.assertEqual(duplicates, [])

    def test_select_all_and_select_none_fail_corpus_expectations(self):
        self.registry()
        gold = json.loads((ROOT / "evals/policy-v2-gold.json").read_text())["scenarios"]
        choices = [label["selection"] for s in gold.values() for labels in s["decisions"].values() for label in labels.values()]
        self.assertGreater(sum(choice == "not_relevant" for choice in choices), 0)
        self.assertGreater(sum(choice == "relevant" for choice in choices), 0)
        self.assertTrue(any(all(label["selection"] == "not_relevant" for label in labels.values())
                            for s in gold.values() for labels in s["decisions"].values()))
        self.assertTrue(any(sum(label["selection"] == "relevant" for label in labels.values()) >= 2
                            for s in gold.values() for labels in s["decisions"].values()))


if __name__ == "__main__":
    unittest.main()
