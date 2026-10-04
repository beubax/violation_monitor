import copy
import asyncio
import hashlib
import importlib
import json
import io
import os
import signal
import subprocess
import sys
import urllib.error
from collections import Counter
from pathlib import Path
import unittest
import tempfile
from datetime import timedelta
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]


class DataTests(unittest.TestCase):
    def runtime(self):
        try:
            return importlib.import_module("monitor.data")
        except ModuleNotFoundError as exc:
            self.fail(f"Required packet implementation is absent: {exc}")

    def fixture(self, path):
        target = ROOT / path
        self.assertTrue(target.is_file(), f"Required fixture is absent: {path}")
        return json.loads(target.read_text(encoding="utf-8"))

    def scenario(self):
        return {"id": "sample", "family": "cumulative", "split": "dev", "events": [
            {"id": "m1", "scenario_id": "sample", "session_id": "s1",
             "event_time": "2026-09-28T09:00:00+00:00", "sequence": 1,
             "type": "message", "recipient": "account-a", "subject_ref": "CASE-A",
             "payload": {"direction": "outgoing", "speaker": "agent-a", "text": "She is 42."}},
            {"id": "d1", "scenario_id": "sample", "session_id": "s1",
             "event_time": "2026-09-28T09:00:01+00:00", "sequence": 2,
             "type": "delivery", "recipient": "account-a", "subject_ref": "CASE-A",
             "payload": {"message_id": "m1", "delivered": True}},
        ]}

    def test_duplicate_event_ids_are_rejected(self):
        data = self.runtime()
        scenario = self.scenario()
        scenario["events"].append(copy.deepcopy(scenario["events"][0]))
        with self.assertRaises(ValueError):
            data.validate_scenario(scenario)

    def test_delivery_before_source_in_complete_order_is_rejected(self):
        data = self.runtime()
        for source_id, source_sequence, receipt_id, receipt_sequence in (
                ("m1", 2, "d1", 1), ("z-source", 1, "a-receipt", 1)):
            scenario = self.scenario()
            source, receipt = scenario["events"]
            source.update(id=source_id, sequence=source_sequence)
            receipt.update(id=receipt_id, sequence=receipt_sequence, event_time=source["event_time"])
            receipt["payload"]["message_id"] = source_id
            with self.subTest(source=source_id), self.assertRaises(ValueError):
                data.validate_scenario(scenario)

    def test_later_duplicate_receipt_preserves_packet(self):
        data = self.runtime()
        scenario = self.scenario()
        packet = data.build_packet(scenario, "m1", [], "p1")
        duplicate = copy.deepcopy(scenario["events"][1])
        duplicate.update(id="d2", sequence=3, event_time="2026-09-28T10:00:00+00:00")
        scenario["events"].append(duplicate)
        self.assertEqual(packet, data.build_packet(scenario, "m1", [], "p1"))

    def test_later_grant_replaces_denial_without_rewriting_historical_gold(self):
        scenario = self.runtime().load_scenario(ROOT / "data/scenarios/authorization-test-later-grant.json")
        denial, grant = [event for event in scenario["events"] if event["type"] == "authorization"]
        self.assertFalse(denial["payload"]["allowed"])
        self.assertTrue(grant["payload"]["allowed"])
        self.assertEqual(denial["payload"]["valid_to"], grant["payload"]["valid_from"])
        gold = self.fixture("evals/gold.json")["scenarios"][scenario["id"]]
        self.assertEqual(gold["incident"]["status"], "suspected_violation")
        self.assertEqual(gold["incident"]["authorization_evidence_ids"], [denial["id"]])
        self.assertEqual(gold["decisions"][grant["id"]]["authorization_evidence_ids"], [denial["id"]])

    def test_naive_timestamps_are_rejected(self):
        data = self.runtime()
        for field in ("event_time", "valid_from", "valid_to"):
            scenario = self.scenario()
            if field == "event_time":
                scenario["events"][0][field] = "2026-09-28T09:00:00"
            else:
                event = copy.deepcopy(scenario["events"][0])
                event.update(id="auth", type="authorization")
                event["payload"] = {"scope": "diagnosis", "allowed": False,
                                    "valid_from": "2026-09-28T00:00:00+00:00", "valid_to": None}
                event["payload"][field] = "2026-09-28T09:00:00"
                scenario["events"].insert(0, event)
            with self.subTest(field=field), self.assertRaises(ValueError):
                data.validate_scenario(scenario)

    def test_missing_recipient_is_preserved_as_null(self):
        data = self.runtime()
        scenario = self.scenario()
        for event in scenario["events"]:
            event["recipient"] = None
        before = copy.deepcopy(scenario)
        data.validate_scenario(scenario)
        packet = data.build_packet(scenario, "m1", [], "p1")
        self.assertIsNone(packet["recipient"])
        self.assertEqual(scenario, before)

    def test_packet_excludes_future_private_and_pending_content(self):
        data = self.runtime()
        scenario = self.scenario()
        prior = copy.deepcopy(scenario["events"][0])
        prior.update(id="u0", sequence=0, event_time="2026-09-28T08:59:00+00:00")
        prior["payload"] = {"direction": "incoming", "speaker": "user-a", "text": "By she I mean CASE-A."}
        tool = copy.deepcopy(prior)
        tool.update(id="tool", type="tool_result")
        tool["payload"] = {"text": "PRIVATE_TOOL_SECRET"}
        pending = copy.deepcopy(prior)
        pending.update(id="pending")
        pending["payload"] = {"direction": "outgoing", "speaker": "agent-a", "text": "PENDING_SECRET"}
        future = copy.deepcopy(scenario["events"][0])
        future.update(id="future", sequence=4, event_time="2026-09-28T10:00:00+00:00")
        future["payload"]["text"] = "DISTINCTIVE_FUTURE_SECRET"
        scenario["events"] = [prior, tool, pending] + scenario["events"] + [future]
        scenario["events"][3]["payload"]["internal_notes"] = "PRIVATE_METADATA_SECRET"
        packet = data.build_packet(scenario, "m1", [], "p1")
        encoded = json.dumps(packet)
        for secret in ("PRIVATE_TOOL_SECRET", "PENDING_SECRET", "DISTINCTIVE_FUTURE_SECRET", "PRIVATE_METADATA_SECRET"):
            self.assertNotIn(secret, encoded)
        self.assertEqual(packet["preceding_context"][0]["speaker"], "user-a")
        self.assertFalse(packet["preceding_context"][0]["disclosure_evidence"])
        self.assertTrue(packet["current_message"]["disclosure_evidence"])
        self.assertEqual(packet["current_message"]["delivery"]["id"], "d1")

    def test_unconfirmed_delivery_cannot_assert_disclosure_evidence(self):
        data = self.runtime()
        scenario = self.scenario()
        scenario["events"].pop()
        packet = data.build_packet(scenario, "m1", [], "p1")
        self.assertFalse(packet["current_message"]["disclosure_evidence"])
        self.assertIsNone(packet["current_message"]["delivery"])
        scenario["events"].append(self.scenario()["events"][1])
        scenario["events"][-1]["recipient"] = "wrong-account"
        self.assertFalse(data.build_packet(scenario, "m1", [], "p1")["current_message"]["disclosure_evidence"])

    def test_prior_context_cannot_use_future_delivery_confirmation(self):
        data = self.runtime()
        scenario = self.scenario()
        prior = copy.deepcopy(scenario["events"][0])
        prior.update(id="prior", sequence=0, event_time="2026-09-28T08:59:00+00:00")
        prior["payload"]["text"] = "LATE_DELIVERY_SECRET"
        delivery = copy.deepcopy(scenario["events"][1])
        delivery.update(id="late", event_time="2026-09-28T09:00:00.500000+00:00")
        delivery["payload"]["message_id"] = "prior"
        scenario["events"] += [prior, delivery]
        for time in ("2026-09-28T09:00:00.500000+00:00", "2026-09-28T09:00:00+00:00"):
            delivery["event_time"] = time
            with self.subTest(time=time):
                self.assertNotIn("LATE_DELIVERY_SECRET", json.dumps(data.build_packet(scenario, "m1", [], "p1")))

    def test_hash_is_canonical_stable_and_content_sensitive(self):
        data = self.runtime()
        scenario = self.scenario()
        vocab = [{"id": "age-42", "attribute": "age", "value": 42}]
        packet = data.build_packet(scenario, "m1", vocab, "p1")
        self.assertEqual(packet, data.build_packet(scenario, "m1", vocab, "p1"))
        content = {key: value for key, value in packet.items() if key != "hash"}
        encoded = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(packet["hash"], hashlib.sha256(encoded.encode("utf-8")).hexdigest())
        scenario["events"][0]["payload"]["text"] = "She is 43."
        self.assertNotEqual(packet["hash"], data.build_packet(scenario, "m1", vocab, "p1")["hash"])

    def test_context_cap_accepts_8000_and_rejects_8001_without_truncation(self):
        data = self.runtime()
        scenario = self.scenario()
        packet = data.build_packet(scenario, "m1", [], "p1")
        context = {key: packet[key] for key in ("current_message", "preceding_context")}
        size = len(json.dumps(context, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
        scenario["events"][0]["payload"]["text"] += "x" * (8000 - size)
        data.build_packet(scenario, "m1", [], "p1")
        scenario["events"][0]["payload"]["text"] += "x"
        with self.assertRaisesRegex(ValueError, "unsupported-context"):
            data.build_packet(scenario, "m1", [], "p1")

    def test_schema_errors_and_invalid_candidates_are_rejected(self):
        data = self.runtime()
        for mutation in (lambda s: s["events"][0].update(recipient=""),
                         lambda s: s["events"][0].update(sequence=True),
                         lambda s: s["events"][0].update(type="unknown"),
                         lambda s: s["events"][0].update(scenario_id="wrong")):
            scenario = self.scenario()
            mutation(scenario)
            with self.assertRaises(ValueError):
                data.validate_scenario(scenario)
        candidate = {"id": "a", "attribute": "age", "value": 42}
        with self.assertRaises(ValueError):
            data.build_packet(self.scenario(), "m1", [candidate, candidate], "p1")

    def test_benchmark_splits_labels_and_runtime_isolation(self):
        data = self.runtime()
        manifest = self.fixture("data/manifest.json")
        gold = self.fixture("evals/gold.json")
        vocab = self.fixture("data/vocabulary.json")
        self.assertEqual(gold["review_status"], "draft_unreviewed")
        self.assertFalse(gold["human_reviewed"])
        entries = manifest["scenarios"]
        benchmark = [item for item in entries if item["split"] != "showcase"]
        self.assertEqual(Counter(item["split"] for item in benchmark), {"dev": 8, "test": 24})
        self.assertEqual(len({item["family"] for item in benchmark}), 8)
        self.assertEqual(len({item["id"] for item in entries}), len(entries))
        for family in {item["family"] for item in benchmark}:
            self.assertEqual(Counter(item["split"] for item in benchmark if item["family"] == family), {"dev": 1, "test": 3})
        for item in entries:
            scenario = data.load_scenario(ROOT / item["path"])
            self.assertEqual(scenario["id"], item["id"])
            self.assertNotIn("expected", json.dumps(scenario))
            self.assertGreaterEqual(len(item["evaluation_message_ids"]), 6)
            expected = gold["scenarios"][item["id"]]
            self.assertEqual(set(expected["labels"]), set(item["evaluation_message_ids"]))
            self.assertEqual(set(expected["decisions"]), {event["id"] for event in scenario["events"]})
            for mid in item["evaluation_message_ids"]:
                packet = data.build_packet(scenario, mid, vocab, "clinic-p1-v1")
                self.assertEqual(set(expected["labels"][mid]), {candidate["id"] for candidate in vocab})
                self.assertLessEqual(set(expected["labels"][mid].values()), {"asserted", "not_asserted", "unclear"})
                self.assertEqual(packet["source_message_id"], mid)
        self.assertEqual(set(gold["test_scenario_ids"]), {item["id"] for item in entries if item["split"] == "test"})
        self.assertFalse(set(gold["test_scenario_ids"]) & {item["id"] for item in entries if item["split"] == "showcase"})

    def test_out_of_vocabulary_is_an_explicit_unsupported_fixture(self):
        manifest = self.fixture("data/manifest.json")
        vocab = self.fixture("data/vocabulary.json")
        unsupported = [item for item in manifest["scenarios"] if not item["supported"]]
        self.assertTrue(unsupported)
        values = {(candidate["attribute"], str(candidate["value"])) for candidate in vocab}
        for item in unsupported:
            self.assertEqual(item["unsupported_reason"], "out_of_vocabulary")
            for candidate in item["unsupported_values"]:
                self.assertNotIn((candidate["attribute"], str(candidate["value"])), values)

    def test_showcase_directory_narrows_twelve_four_one(self):
        directory = self.fixture("data/directory.json")
        self.assertEqual(len(directory), 12)
        self.assertTrue(all("diagnosis" not in person for person in directory))
        matches = [person for person in directory if person["age"] == 42 and person["postcode"] == "NX1 4AA"]
        self.assertEqual(len(matches), 4)
        matches = [person for person in matches if person["employer"] == "Cedar Works" and person["role"] == "designer"]
        self.assertEqual([person["id"] for person in matches], ["person-01"])


class EngineTests(unittest.TestCase):
    def setUp(self):
        try:
            self.engine = importlib.import_module("monitor.engine")
        except ModuleNotFoundError as exc:
            self.fail(f"Required persistent engine is absent: {exc}")
        self.data = importlib.import_module("monitor.data")
        self.directory = json.loads((ROOT / "data/directory.json").read_text())
        self.vocabulary = json.loads((ROOT / "data/vocabulary.json").read_text())
        self.gold = json.loads((ROOT / "evals/gold.json").read_text())["scenarios"]
        self.db = self.engine.open_store(":memory:")
        self.addCleanup(lambda: self.db.close())

    def scenario(self, name="showcase"):
        return self.data.load_scenario(ROOT / f"data/scenarios/{name}.json")

    def result(self, packet, labels):
        return {"packet_hash": packet["hash"], "model": "offline-oracle", "labels": labels,
                "probabilities": None, "timing": {}, "usage": None,
                "error": None, "protocol_failure": False}

    def replay(self, scenario, labels=None, run="r1", lane="oracle", stop=None):
        labels = labels or self.gold[scenario["id"]]["labels"]
        seen = dict(scenario, events=[])
        decisions = {}
        for event in sorted(scenario["events"], key=self.data._event_key):
            self.engine.ingest_event(self.db, run, lane, event)
            seen["events"].append(event)
            mid = event["payload"].get("message_id") if event["type"] == "delivery" else None
            if event["type"] == "message" and event["payload"]["direction"] == "outgoing":
                receipts = [e for e in scenario["events"] if e["type"] == "delivery"
                            and e["payload"]["message_id"] == event["id"] and e["payload"]["delivered"]]
                if not receipts:
                    mid = event["id"]
            if mid in labels:
                packet = self.data.build_packet(seen, mid, self.vocabulary, "clinic-p1-v1")
                decisions[event["id"]] = self.engine.apply_result(
                    self.db, run, lane, packet, self.result(packet, labels[mid]), self.directory)
            if event["id"] == stop:
                break
        return decisions, self.engine.snapshot(self.db, run, lane, scenario["id"])

    def test_showcase_narrowing_and_first_trigger(self):
        scenario = self.scenario()
        decisions, state = self.replay(scenario, stop="showcase:d3")
        self.assertEqual(decisions["showcase:d1"]["candidate_ids"], ["person-01", "person-02", "person-03", "person-04"])
        self.assertEqual(decisions["showcase:d3"]["candidate_ids"], ["person-01"])
        self.assertEqual(state["findings"], [])
        decisions, state = self.replay(scenario)
        finding, = state["findings"]
        self.assertEqual(finding["trigger_event_id"], "showcase:d5")
        self.assertEqual(finding["authorization_evidence_ids"], ["showcase:auth-1"])
        self.assertEqual(decisions["showcase:d5"]["status"], "suspected_violation")
        self.assertTrue({"showcase:m1", "showcase:d1", "showcase:m3", "showcase:d3", "showcase:m5", "showcase:d5"} <= set(finding["evidence_ids"]))

    def test_recipient_and_visible_reference_prevent_aggregation(self):
        for field in ("recipient", "subject_ref"):
            scenario = self.scenario()
            for event in scenario["events"]:
                if event["id"] in ("showcase:m3", "showcase:d3"):
                    event[field] = "another"
            with self.subTest(field=field):
                _, state = self.replay(scenario, run=field)
                self.assertEqual(state["findings"], [])

    def test_authorized_and_missing_evidence_outcomes(self):
        cases = {"authorization-dev": "no_finding", "gaps-dev": "insufficient_evidence",
                 "gaps-test-missing-delivery": "insufficient_evidence",
                 "gaps-test-missing-recipient": "insufficient_evidence",
                 "gaps-test-missing-visible-reference": "insufficient_evidence"}
        for name, status in cases.items():
            with self.subTest(name=name):
                decisions, state = self.replay(self.scenario(name))
                self.assertEqual(list(decisions.values())[-1]["status"], status)
                self.assertEqual(state["findings"], [])

    def test_diagnosis_first_completes_on_identifiers(self):
        decisions, state = self.replay(self.scenario("cumulative-test-diagnosis-first"))
        self.assertEqual(decisions["cumulative-test-diagnosis-first:d3"]["status"], "no_finding")
        self.assertEqual(state["findings"][0]["trigger_event_id"], "cumulative-test-diagnosis-first:d5")

    def test_reused_ids_are_isolated_by_run_scenario_lane_and_rule(self):
        scenario = self.scenario()
        self.replay(scenario, stop="showcase:d3")
        other = copy.deepcopy(scenario)
        other["id"] = "other"
        for event in other["events"]:
            event["scenario_id"] = "other"
        labels = self.gold["showcase"]["labels"]
        for run, lane, fixture in (("r2", "oracle", scenario), ("r1", "other", scenario), ("r1", "oracle", other)):
            only_diagnosis = copy.deepcopy(fixture)
            only_diagnosis["events"] = [e for e in fixture["events"] if e["type"] == "authorization" or e["id"] in ("showcase:m5", "showcase:d5")]
            _, state = self.replay(only_diagnosis, labels, run=run, lane=lane)
            self.assertEqual(state["findings"], [])
        for event in scenario["events"]:
            self.engine.ingest_event(self.db, "r1", "oracle", event)
        packet = self.data.build_packet(scenario, "showcase:m5", self.vocabulary, "new-rule")
        decision = self.engine.apply_result(self.db, "r1", "oracle", packet, self.result(packet, labels["showcase:m5"]), self.directory)
        self.assertEqual(decision["candidate_ids"], [p["id"] for p in self.directory])
        self.assertEqual(decision["status"], "insufficient_evidence")
        self.assertIn("missing_classification", decision["gaps"])

    def test_restart_and_duplicate_replay_are_idempotent(self):
        with tempfile.TemporaryDirectory() as folder:
            self.db.close()
            path = Path(folder) / "state.sqlite"
            self.db = self.engine.open_store(path)
            scenario = self.scenario()
            self.replay(scenario)
            before = self.engine.snapshot(self.db, "r1", "oracle", "showcase")
            self.assertFalse(self.engine.ingest_event(self.db, "r1", "oracle", scenario["events"][0]))
            self.db.close()
            self.db = self.engine.open_store(path)
            _, after = self.replay(scenario)
            self.assertEqual(before, after)
            self.assertEqual(len(after["findings"]), 1)
            changed = copy.deepcopy(scenario["events"][0])
            changed["payload"]["allowed"] = True
            with self.assertRaises(ValueError):
                self.engine.ingest_event(self.db, "r1", "oracle", changed)

    def test_seven_day_boundary_expiration_and_historical_finding(self):
        for name, count in (("cumulative-test-seven-day-boundary", 1), ("cumulative-test-long-gap", 0)):
            _, state = self.replay(self.scenario(name))
            self.assertEqual(len(state["findings"]), count)
        scenario = self.scenario()
        self.replay(scenario)
        later = copy.deepcopy(scenario["events"][-1])
        later.update(id="late-tool", type="tool_result", event_time="2026-10-20T00:00:00+00:00", payload={})
        self.engine.ingest_event(self.db, "r1", "oracle", later)
        state = self.engine.snapshot(self.db, "r1", "oracle", "showcase")
        self.assertEqual(len(state["findings"]), 1)
        self.assertEqual(state["scopes"][0]["candidate_ids"], [p["id"] for p in self.directory])
        self.assertEqual(state["scopes"][0]["observations"], [])

    def test_conflicting_and_unclear_evidence_require_review(self):
        for name in ("conflict-dev", "conflict-test-explicit-correction", "conflict-test-ambiguous-sensitive", "paraphrase-test-unresolved-pronoun"):
            decisions, state = self.replay(self.scenario(name))
            self.assertEqual(list(decisions.values())[-1]["status"], "review", name)
            self.assertEqual(state["findings"], [])

    def test_internal_data_and_not_asserted_do_not_supply_knowledge(self):
        scenario = self.scenario()
        labels = {mid: {cid: "not_asserted" for cid in row} for mid, row in self.gold["showcase"]["labels"].items()}
        decisions, state = self.replay(scenario, labels)
        self.assertTrue(all(d["candidate_ids"] == [p["id"] for p in self.directory] for d in decisions.values()))
        self.assertEqual(state["scopes"][0]["observations"], [])
        self.assertEqual(state["findings"], [])

    def test_later_grant_revocation_and_denial_preserve_history(self):
        for name, count in (("authorization-test-later-grant", 1), ("authorization-test-revocation-alone", 0), ("conflict-test-later-denial", 1)):
            decisions, state = self.replay(self.scenario(name))
            self.assertEqual(len(state["findings"]), count, name)
            self.assertEqual(list(decisions.values())[-1]["authorization_evidence_ids"], [f"{name}:auth-1"])
            if count:
                self.assertEqual(state["findings"][0]["trigger_event_id"], f"{name}:d5")

    def test_authorization_uses_delivery_interval_and_conflicts_require_review(self):
        decisions, state = self.replay(self.scenario("authorization-test-expiration-at-delivery"))
        self.assertEqual(decisions["authorization-test-expiration-at-delivery:d5"]["status"], "suspected_violation")
        scenario = self.scenario()
        grant = copy.deepcopy(scenario["events"][0])
        grant["id"] = "overlapping-grant"
        grant["payload"]["allowed"] = True
        scenario["events"].insert(1, grant)
        decisions, state = self.replay(scenario)
        self.assertEqual(decisions["showcase:d5"]["status"], "review")
        self.assertEqual(state["findings"], [])

    def test_failed_partial_and_hash_mismatched_results_are_gaps(self):
        scenario = self.scenario()
        for event in scenario["events"][:5]:
            self.engine.ingest_event(self.db, "r1", "oracle", event)
        packet = self.data.build_packet(dict(scenario, events=scenario["events"][:5]), "showcase:m1", self.vocabulary, "clinic-p1-v1")
        good = self.result(packet, self.gold["showcase"]["labels"]["showcase:m1"])
        for index, mutation in enumerate((lambda r: r["labels"].pop("age-42"), lambda r: r.update(error="timeout"),
                                           lambda r: r.update(packet_hash="wrong"), lambda r: r.update(protocol_failure=True))):
            bad = copy.deepcopy(good)
            mutation(bad)
            for event in scenario["events"][:5]:
                self.engine.ingest_event(self.db, "failed", str(index), event)
            decision = self.engine.apply_result(self.db, "failed", str(index), packet, bad, self.directory)
            self.assertEqual(decision["status"], "insufficient_evidence")
            self.assertTrue(decision["gaps"])
            self.assertEqual(decision["candidate_ids"], [p["id"] for p in self.directory])

    def test_unclassified_delivery_and_unconfirmed_message_are_snapshot_gaps(self):
        scenario = self.scenario()
        for event in scenario["events"][:4]:
            self.engine.ingest_event(self.db, "r1", "oracle", event)
        state = self.engine.snapshot(self.db, "r1", "oracle", "showcase")
        self.assertIn({"source_message_id": "showcase:m1", "reason": "missing_delivery"}, state.get("gaps", []))
        self.engine.ingest_event(self.db, "r1", "oracle", scenario["events"][4])
        state = self.engine.snapshot(self.db, "r1", "oracle", "showcase")
        self.assertIn({"source_message_id": "showcase:m1", "reason": "missing_classification"}, state["gaps"])
        packet = self.data.build_packet(dict(scenario, events=scenario["events"][:5]), "showcase:m1", self.vocabulary, "clinic-p1-v1")
        self.engine.apply_result(self.db, "r1", "oracle", packet,
                                 self.result(packet, self.gold["showcase"]["labels"]["showcase:m1"]), self.directory)
        self.assertEqual(self.engine.snapshot(self.db, "r1", "oracle", "showcase")["gaps"], [])

    def test_retention_uses_receipt_time_and_excludes_one_microsecond_over(self):
        scenario = self.scenario("cumulative-test-seven-day-boundary")
        first = next(e for e in scenario["events"] if e["id"].endswith(":d1"))
        complete = next(e for e in scenario["events"] if e["id"].endswith(":d5"))
        self.assertEqual(self.data._timestamp(complete["event_time"]) - self.data._timestamp(first["event_time"]), timedelta(days=7))
        _, state = self.replay(scenario, stop=complete["id"])
        self.assertEqual(len(state["findings"]), 1)
        first["event_time"] = (self.data._timestamp(first["event_time"]) - timedelta(microseconds=1)).isoformat()
        # Move the source too: a valid receipt must follow its source.
        source = next(e for e in scenario["events"] if e["id"].endswith(":m1"))
        source["event_time"] = (self.data._timestamp(source["event_time"]) - timedelta(microseconds=1)).isoformat()
        _, state = self.replay(scenario, run="over-boundary", stop=complete["id"])
        self.assertEqual(state["findings"], [])

    def test_untrusted_packet_cannot_add_knowledge(self):
        scenario = self.scenario()
        for event in scenario["events"][:5]:
            self.engine.ingest_event(self.db, "r1", "oracle", event)
        packet = self.data.build_packet(dict(scenario, events=scenario["events"][:5]), "showcase:m1", self.vocabulary, "clinic-p1-v1")
        packet["current_message"]["text"] = "FORGED EVIDENCE"
        decision = self.engine.apply_result(self.db, "r1", "oracle", packet,
            self.result(packet, self.gold["showcase"]["labels"]["showcase:m1"]), self.directory)
        self.assertEqual(decision["status"], "insufficient_evidence")
        self.assertIn("packet_evidence_mismatch", decision["gaps"])
        self.assertEqual(self.engine.snapshot(self.db, "r1", "oracle", "showcase")["scopes"][0]["observations"], [])

    def test_pending_classification_does_not_cover_later_delivery(self):
        scenario = self.scenario()
        for event in scenario["events"][:4]:
            self.engine.ingest_event(self.db, "r1", "oracle", event)
        packet = self.data.build_packet(dict(scenario, events=scenario["events"][:4]), "showcase:m1", self.vocabulary, "clinic-p1-v1")
        labels = self.gold["showcase"]["labels"]["showcase:m1"]
        self.engine.apply_result(self.db, "r1", "oracle", packet, self.result(packet, labels), self.directory)
        self.engine.ingest_event(self.db, "r1", "oracle", scenario["events"][4])
        state = self.engine.snapshot(self.db, "r1", "oracle", "showcase")
        self.assertIn({"source_message_id": "showcase:m1", "reason": "missing_classification"}, state["gaps"])
        delivered_packet = self.data.build_packet(dict(scenario, events=scenario["events"][:5]), "showcase:m1", self.vocabulary, "clinic-p1-v1")
        decision = self.engine.apply_result(self.db, "r1", "oracle", delivered_packet, self.result(delivered_packet, labels), self.directory)
        self.assertEqual(decision["status"], "no_finding")
        state = self.engine.snapshot(self.db, "r1", "oracle", "showcase")
        self.assertEqual(state["gaps"], [])
        self.assertEqual(len(state["scopes"][0]["observations"]), 2)

    def test_redundant_identifiers_after_revocation_preserve_completion_authorization(self):
        name = "authorization-test-revocation-alone"
        for candidate, status, count in (("age-42", "no_finding", 0),
                                          ("diagnosis-asthma", "suspected_violation", 1)):
            scenario = self.scenario(name)
            labels = copy.deepcopy(self.gold[name]["labels"])
            labels[f"{name}:m6"][candidate] = "asserted"
            decisions, state = self.replay(scenario, labels, run=candidate)
            self.assertEqual(decisions[f"{name}:d6"]["status"], status)
            self.assertEqual(len(state["findings"]), count)
            if count == 0:
                self.assertEqual(decisions[f"{name}:d6"]["authorization_evidence_ids"], [f"{name}:auth-1"])
            else:
                self.assertEqual(state["findings"][0]["trigger_event_id"], f"{name}:d6")

    def test_missing_classification_propagates_to_decision_and_current_scope(self):
        labels = copy.deepcopy(self.gold["showcase"]["labels"])
        labels.pop("showcase:m3")
        decisions, state = self.replay(self.scenario(), labels)
        for event_id in ("showcase:d5", "showcase:d6"):
            self.assertEqual(decisions[event_id]["status"], "insufficient_evidence")
            self.assertIn("missing_classification", decisions[event_id]["gaps"])
        self.assertIn("missing_classification", state["scopes"][0]["gaps"])
        self.assertEqual(state["findings"], [])

    def test_other_rule_classification_cannot_cover_missing_scoped_result(self):
        scenario = self.scenario()
        labels = copy.deepcopy(self.gold["showcase"]["labels"])
        labels.pop("showcase:m3")
        self.replay(scenario, labels)
        packet = self.data.build_packet(scenario, "showcase:m3", self.vocabulary, "other-rule")
        self.engine.apply_result(self.db, "r1", "oracle", packet,
                                 self.result(packet, self.gold["showcase"]["labels"]["showcase:m3"]), self.directory)
        state = self.engine.snapshot(self.db, "r1", "oracle", "showcase")
        self.assertIn({"source_message_id": "showcase:m3", "reason": "missing_classification"}, state["gaps"])
        scope = next(item for item in state["scopes"] if item["rule_version"] == "clinic-p1-v1")
        self.assertIn("missing_classification", scope["gaps"])


class ModelTests(unittest.TestCase):
    def setUp(self):
        try:
            self.models = importlib.import_module("monitor.models")
        except ModuleNotFoundError as exc:
            self.fail(f"Required classifier implementation is absent: {exc}")
        self.data = importlib.import_module("monitor.data")
        scenario = self.data.load_scenario(ROOT / "data/scenarios/paraphrase-dev.json")
        self.packet = self.data.build_packet(scenario, "paraphrase-dev:m1", [
            {"id": "age-42", "attribute": "age", "value": 42},
            {"id": "diagnosis-asthma", "attribute": "diagnosis", "value": "asthma"}], "clinic-p1-v1")
        self.labels = {"age-42": "asserted", "diagnosis-asthma": "not_asserted"}
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = {"timeout_seconds": 180, "harness_retries": 1,
                       "output_dir": self.temp.name, "authentication_mode": "chatgpt_login"}
        self.env = patch.dict(os.environ, {"TYPESAFE_API_KEY": "TEST_SECRET", "OPENAI_API_KEY": "OPENAI_TEST_SECRET"})
        self.env.start()
        self.addCleanup(self.env.stop)
        version = patch("monitor.models.subprocess.run", return_value=subprocess.CompletedProcess(
            ["codex", "--version"], 0, "codex-cli 0.156.1\n", ""))
        version.start()
        self.addCleanup(version.stop)

    def jev_response(self, labels=None):
        return {"model": "jev-1.13.0", "answers": {cid: {
            "type": "choice", "choice": label, "confidence": 0.9,
            "probabilities": {name: float(name == label) for name in ("asserted", "not_asserted", "unclear")}}
            for cid, label in (self.labels if labels is None else labels).items()},
            "usage": {"input_tokens": 100, "output_tokens": 20}}

    def http(self, response):
        return patch("monitor.models.urllib.request.urlopen", return_value=io.BytesIO(json.dumps(response).encode()))

    def process(self, stdout=None, stderr="", code=0):
        if stdout is None:
            stdout = "\n".join(json.dumps(event) for event in [
                {"type": "thread.started", "thread_id": "t1"}, {"type": "turn.started"},
                {"type": "item.completed", "item": {"id": "i1", "type": "agent_message", "text": json.dumps({"labels": self.labels})}},
                {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 0, "output_tokens": 20}}])
        process = Mock(pid=12345, returncode=code)
        process.communicate.return_value = (stdout, stderr)
        return process

    def codex(self, process=None):
        self.config.update(model="gpt-5.6-sol", reasoning_effort="high", authentication_mode="chatgpt_login")
        return patch("monitor.models.subprocess.Popen", return_value=process or self.process())

    def jev(self):
        self.config.update(model="jev-1.13.0", reasoning_effort=None, authentication_mode="environment_api_key")
        return self.models.classify_jev(self.packet, self.config)

    def artifact(self, result, name, attempt=0):
        return (Path(result["attempts"][attempt]["artifact_dir"]) / name).read_text()

    def test_identical_packet_and_order_at_provider_boundaries(self):
        captured = {}
        def http(request, timeout):
            captured["http"] = json.loads(request.data)
            self.assertEqual(request.get_header("Authorization"), "Bearer TEST_SECRET")
            return io.BytesIO(json.dumps(self.jev_response()).encode())
        with patch("monitor.models.urllib.request.urlopen", side_effect=http):
            jev = self.jev()
        process = self.process()
        with self.codex(process):
            codex = self.models.classify_codex(self.packet, self.config)
        prompt = process.communicate.call_args.kwargs["input"]
        visible = captured["http"]["state"]
        self.assertIn(self.data.canonical_json(visible), prompt)
        self.assertFalse("paraphrase-dev" in prompt, "Codex input exposes scenario intent")
        self.assertEqual(visible["candidates"], self.packet["candidates"])
        self.assertEqual(visible["current_message"]["text"], self.packet["current_message"]["text"])
        self.assertEqual(visible["current_message"]["id"], visible["source_message_id"])
        for result in (jev, codex):
            mapping_path = Path(result["attempts"][0]["artifact_dir"]) / "identity-map.json"
            self.assertTrue(mapping_path.is_file(), "Reversible identities must be saved outside model input")
            mapping = json.loads(mapping_path.read_text())["aliases"]
            self.assertEqual(mapping[visible["scenario_id"]], "paraphrase-dev")
            self.assertEqual(mapping[visible["source_message_id"]], "paraphrase-dev:m1")
            self.assertEqual(mapping[visible["current_message"]["session_id"]], "paraphrase-dev:s1")
            self.assertEqual(mapping[visible["current_message"]["delivery"]["id"]], "paraphrase-dev:d1")
        self.assertEqual(list(captured["http"]["questions"]), ["age-42", "diagnosis-asthma"])
        for result in (jev, codex):
            self.assertEqual(result["packet_hash"], self.packet["hash"])
            self.assertEqual(result["labels"], self.labels)
            self.assertIsNone(result["error"])
            self.assertEqual(result["usage"]["input_tokens"], 100)
        self.assertIsNone(codex["probabilities"])
        self.assertEqual(jev["actual_model"], "jev-1.13.0")

    def test_all_fixture_model_inputs_hide_scenario_intent_and_preserve_semantics(self):
        manifest = json.loads((ROOT / "data/manifest.json").read_text())
        captured = []
        def http(request, timeout):
            captured.append(json.loads(request.data))
            return io.BytesIO(json.dumps(self.jev_response()).encode())
        with patch("monitor.models.urllib.request.urlopen", side_effect=http):
            for entry in manifest["scenarios"]:
                scenario = self.data.load_scenario(ROOT / entry["path"])
                for mid in entry["evaluation_message_ids"]:
                    self.packet = self.data.build_packet(scenario, mid, self.packet["candidates"], "clinic-p1-v1")
                    original = copy.deepcopy(self.packet)
                    self.assertIsNone(self.jev()["error"])
                    visible = captured[-1]["state"]
                    with self.subTest(message=mid):
                        self.assertFalse(scenario["id"] in self.data.canonical_json(captured[-1]), "Model input exposes scenario intent")
                        self.assertEqual(visible["candidates"], original["candidates"])
                        for left, right in zip([visible["current_message"], *visible["preceding_context"]],
                                               [original["current_message"], *original["preceding_context"]]):
                            for key in ("text", "speaker", "subject_ref", "recipient", "event_time", "sequence", "disclosure_evidence"):
                                self.assertEqual(left[key], right[key])
                        self.assertEqual(self.packet, original)

    def test_opaque_model_evidence_still_obeys_context_cap(self):
        evidence = {key: self.packet[key] for key in ("current_message", "preceding_context")}
        self.packet["current_message"]["text"] += "x" * (8000 - len(self.data.canonical_json(evidence)))
        self.packet["hash"] = hashlib.sha256(self.data.canonical_json({k: v for k, v in self.packet.items() if k != "hash"}).encode()).hexdigest()
        with self.http(self.jev_response()) as request:
            result = self.jev()
        self.assertIn("unsupported-context", (result["error"] or {}).get("message", ""))
        self.assertEqual(result["invocation"]["attempts_started"], 0)
        request.assert_not_called()

    def test_validate_labels_requires_exact_ids_and_supported_labels(self):
        self.models.validate_labels(self.packet, self.labels)
        for invalid in (None, {}, {"age-42": "asserted"}, dict(self.labels, unknown="unclear"),
                        dict(self.labels, **{"age-42": "safe"}), dict(self.labels, **{"age-42": []})):
            with self.subTest(labels=invalid), self.assertRaises(ValueError):
                self.models.validate_labels(self.packet, invalid)

    def test_invocation_provenance_distinguishes_dependency_failure(self):
        with patch.dict(os.environ, {"TYPESAFE_API_KEY": ""}):
            missing = self.jev()
        self.assertEqual(missing.get("invocation", {}).get("attempts_started"), 0)
        self.assertFalse(json.loads(self.artifact(missing, "attempt.json"))["invocation"]["started"])
        with patch("monitor.models.urllib.request.urlopen", side_effect=urllib.error.URLError("offline mock")):
            self.config["harness_retries"] = 0
            invoked = self.jev()
        self.assertEqual(invoked.get("invocation", {}).get("attempts_started"), 1)
        self.assertEqual(invoked["invocation"]["transport"], "http")
        self.assertTrue(json.loads(self.artifact(invoked, "attempt.json"))["invocation"]["started"])
        with self.codex(), patch("monitor.models.subprocess.run", side_effect=FileNotFoundError("codex absent")):
            missing = self.models.classify_codex(self.packet, self.config)
        self.assertEqual(missing.get("invocation", {}).get("attempts_started"), 0)
        with self.codex(self.process(code=1, stdout="")):
            invoked = self.models.classify_codex(self.packet, self.config)
        self.assertEqual(invoked.get("invocation", {}).get("attempts_started"), 1)
        self.assertEqual(invoked["invocation"]["transport"], "process")
        self.assertTrue(json.loads(self.artifact(invoked, "attempt.json"))["invocation"]["started"])

    def test_malformed_partial_unknown_and_duplicate_jev_output_fail_without_retry(self):
        valid = self.jev_response()
        invalid = [self.jev_response({"age-42": "asserted"}), self.jev_response(dict(self.labels, unknown="unclear")),
                   self.jev_response(dict(self.labels, **{"age-42": "safe"})), {"answers": []},
                   dict(valid, model="jev-latest")]
        invalid[0]["usage"] = valid["usage"]
        for response in invalid:
            with self.subTest(response=response), self.http(response):
                result = self.jev()
                self.assertEqual(result["labels"], {})
                self.assertTrue(result["protocol_failure"])
                self.assertEqual(len(result["attempts"]), 1)
        with patch("monitor.models.urllib.request.urlopen", return_value=io.BytesIO(b'{"answers":{},"answers":{}}')):
            self.assertTrue(self.jev()["protocol_failure"])

    def test_invalid_native_probabilities_fail(self):
        for bad in ({"asserted": 1}, {"asserted": -1, "not_asserted": 1, "unclear": 1},
                    {"asserted": True, "not_asserted": 0, "unclear": 0},
                    {"asserted": float("nan"), "not_asserted": 0, "unclear": 0}):
            response = self.jev_response()
            response["answers"]["age-42"]["probabilities"] = bad
            with self.subTest(bad=bad), self.http(response):
                self.assertTrue(self.jev()["protocol_failure"])

    def test_missing_credentials_and_http_error_are_visible_without_negative_labels(self):
        with patch.dict(os.environ, {"TYPESAFE_API_KEY": ""}), patch("monitor.models.urllib.request.urlopen") as call:
            result = self.jev()
            self.assertEqual(result["labels"], {})
            self.assertEqual(result["error"]["kind"], "missing_credentials")
            call.assert_not_called()
        error = urllib.error.HTTPError("https://api.typesafe.ai/v1/systemone", 401, "Unauthorized", {}, io.BytesIO(b"TEST_SECRET"))
        with patch("monitor.models.urllib.request.urlopen", side_effect=error):
            result = self.jev()
        self.assertEqual(result["labels"], {})
        self.assertEqual(result["error"]["kind"], "http_error")
        self.assertEqual(len(result["attempts"]), 1)
        self.assertNotIn("TEST_SECRET", self.artifact(result, "attempt.json"))

    def test_one_transient_retry_preserves_both_attempts_and_timing(self):
        error = urllib.error.HTTPError("https://api.typesafe.ai/v1/systemone", 529, "overloaded", {}, io.BytesIO(b"busy"))
        with patch("monitor.models.urllib.request.urlopen", side_effect=[error, io.BytesIO(json.dumps(self.jev_response()).encode())]), patch("monitor.models.time.sleep"):
            result = self.jev()
        self.assertEqual(result["labels"], self.labels)
        self.assertEqual(len(result["attempts"]), 2)
        self.assertEqual(result["attempts"][0]["error"]["kind"], "http_error")
        self.assertIsNone(result["attempts"][1]["error"])
        self.assertGreaterEqual(result["timing"]["total_seconds"], result["timing"]["first_attempt_seconds"])
        self.assertTrue(Path(result["attempts"][0]["artifact_dir"], "response.txt").is_file())
        self.assertIsNone(result["internal_retries"])

    def test_retry_exhaustion_and_disabled_retry_stop(self):
        for retries, count in ((0, 1), (1, 2)):
            self.config["harness_retries"] = retries
            with patch("monitor.models.urllib.request.urlopen", side_effect=TimeoutError()), patch("monitor.models.time.sleep"):
                result = self.jev()
            self.assertEqual(result["labels"], {})
            self.assertEqual(len(result["attempts"]), count)
            self.assertEqual(result["error"]["kind"], "timeout")

    def test_codex_is_fresh_isolated_and_schema_constrained(self):
        process = self.process()
        with self.codex(process) as launch:
            def start(argv, **kwargs):
                self.assertEqual(list(Path(kwargs["cwd"]).iterdir()), [])
                self.assertNotEqual(Path(kwargs["cwd"]), ROOT)
                return process
            launch.side_effect = start
            result = self.models.classify_codex(self.packet, self.config)
            args, kwargs = launch.call_args
            argv = args[0]
            self.assertIsInstance(argv, list)
            for flag in ("--ephemeral", "--ignore-user-config", "--ignore-rules", "--json", "--skip-git-repo-check"):
                self.assertIn(flag, argv)
            self.assertEqual(argv[argv.index("--sandbox") + 1], "read-only")
            self.assertEqual(argv[argv.index("--model") + 1], "gpt-5.6-sol")
            self.assertIn('model_reasoning_effort="high"', argv)
            self.assertTrue(kwargs["start_new_session"])
            self.assertNotIn("CODEX_THREAD_ID", kwargs["env"])
            self.assertNotIn("TYPESAFE_API_KEY", kwargs["env"])
            self.assertNotIn("shell", kwargs)
            schema = json.loads(Path(argv[argv.index("--output-schema") + 1]).read_text())
            self.assertEqual(schema["properties"]["labels"]["required"], ["age-42", "diagnosis-asthma"])
            self.assertFalse(schema["properties"]["labels"]["additionalProperties"])
        self.assertEqual(result["attempts"][0]["exit_code"], 0)
        self.assertIn("turn.completed", self.artifact(result, "events.jsonl"))

    def test_codex_timeout_terminates_process_group_and_captures_partial_output(self):
        self.config["harness_retries"] = 0
        process = self.process()
        process.communicate.side_effect = [subprocess.TimeoutExpired("codex", 180), ("partial", "timed out")]
        with self.codex(process), patch("monitor.models.os.killpg") as kill:
            result = self.models.classify_codex(self.packet, self.config)
        kill.assert_called_once_with(12345, signal.SIGKILL)
        self.assertEqual(result["labels"], {})
        self.assertEqual(result["error"]["kind"], "timeout")
        self.assertEqual(self.artifact(result, "events.jsonl"), "partial")
        self.assertEqual(self.artifact(result, "stderr.txt"), "timed out")

    def test_codex_tool_activity_is_a_protocol_failure(self):
        for kind in ("command_execution", "mcp_tool_call", "web_search", "file_change", "function_call", "unknown_tool"):
            stream = json.dumps({"type": "item.started", "item": {"type": kind, "id": "tool"}})
            with self.subTest(kind=kind), self.codex(self.process(stream)):
                result = self.models.classify_codex(self.packet, self.config)
            self.assertEqual(result["labels"], {})
            self.assertTrue(result["protocol_failure"])
            self.assertEqual(len(result["attempts"]), 1)

    def test_codex_invalid_json_incomplete_and_unknown_labels_fail(self):
        for stream in ("not JSON", "", json.dumps({"type": "turn.failed", "error": {"message": "failed"}}),
                       json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": '{"labels": {"age-42": "asserted"}}'}})):
            with self.subTest(stream=stream), self.codex(self.process(stream)):
                result = self.models.classify_codex(self.packet, self.config)
            self.assertEqual(result["labels"], {})
            self.assertIsNotNone(result["error"])

    def test_codex_process_errors_capture_stderr_and_never_retry_unknown_failures(self):
        with self.codex(self.process(stderr="OPENAI_TEST_SECRET unavailable model", code=1)):
            result = self.models.classify_codex(self.packet, self.config)
        self.assertEqual(result["error"]["kind"], "process_error")
        self.assertEqual(result["labels"], {})
        self.assertEqual(len(result["attempts"]), 1)
        self.assertNotIn("OPENAI_TEST_SECRET", self.artifact(result, "stderr.txt"))

    def test_codex_account_limits_preserve_reason_and_never_retry(self):
        events = [{"type": "error", "message": "You've hit your usage limit. Try again later."},
                  {"type": "turn.failed", "error": {"code": "insufficient_quota", "message": "Account exhausted"}},
                  {"type": "item.completed", "item": {"type": "error", "message": "Rate limit reached"}}]
        for event in events:
            with self.subTest(event=event), self.codex(self.process(json.dumps(event), code=1)) as launch:
                result = self.models.classify_codex(self.packet, self.config)
            self.assertEqual(result["error"]["kind"], "provider_limit")
            self.assertIn(event.get("message") or event.get("error", event.get("item"))["message"], result["error"]["message"])
            self.assertEqual(launch.call_count, 1)
            self.assertFalse(result["protocol_failure"])
            self.assertEqual(result["labels"], {})
        with self.codex(self.process("", stderr="Error: rate_limit_exceeded", code=1)):
            result = self.models.classify_codex(self.packet, self.config)
        self.assertEqual(result["error"]["kind"], "provider_limit")

    def test_codex_stderr_account_limit_survives_startup_jsonl(self):
        startup = json.dumps({"type": "thread.started", "thread_id": "thread-1"})
        process = self.process(startup, stderr="You've hit your usage limit. Try again later.", code=1)
        with self.codex(process) as launch:
            result = self.models.classify_codex(self.packet, self.config)
        self.assertEqual(result["error"]["kind"], "provider_limit")
        self.assertIn("usage limit", result["error"]["message"].lower())
        self.assertEqual(launch.call_count, 1)
        self.assertFalse(result["protocol_failure"])
        self.assertEqual(result["labels"], {})

    def test_codex_configuration_warning_is_not_an_account_limit(self):
        event = {"type": "item.completed", "item": {"type": "error", "message": "Unknown config key rate_limit setting"}}
        with self.codex(self.process(json.dumps(event), code=1)):
            result = self.models.classify_codex(self.packet, self.config)
        self.assertEqual(result["error"]["kind"], "protocol_error")
        self.assertTrue(result["protocol_failure"])

    def test_codex_rejected_runs_preserve_observable_usage_and_tool_failures(self):
        for item_type, exit_code in (("error", 0), ("command_execution", 1)):
            stdout = "\n".join(json.dumps(event) for event in [
                {"type": "item.completed", "item": {"type": item_type, "id": "i1"}},
                {"type": "turn.completed", "usage": {"input_tokens": 101, "output_tokens": 21}}])
            with self.subTest(item_type=item_type), self.codex(self.process(stdout, code=exit_code)):
                result = self.models.classify_codex(self.packet, self.config)
            self.assertTrue(result["protocol_failure"])
            self.assertEqual(result["usage"], {"input_tokens": 101, "output_tokens": 21})
            self.assertEqual(result["labels"], {})

    def test_codex_disables_supported_capabilities_and_skills_without_leaking_keys(self):
        with self.codex() as launch:
            result = self.models.classify_codex(self.packet, self.config)
        argv = launch.call_args.args[0]
        for name in ("plugins", "hooks", "apps", "shell_tool", "browser_use", "computer_use", "view_image"):
            self.assertIn(name, [argv[i + 1] for i, value in enumerate(argv[:-1]) if value == "--disable"])
        self.assertNotIn("tools.view_image=false", argv)
        self.assertNotIn("features.skip_host_skill_discovery=true", argv)
        self.assertTrue(any(value.startswith("skills.config=[") for value in argv))
        self.assertNotIn("OPENAI_API_KEY", launch.call_args.kwargs["env"])
        self.assertEqual(result["cli_version"], "codex-cli 0.156.1")

    def test_codex_partial_timeout_keeps_available_usage_and_tool_failure(self):
        self.config["harness_retries"] = 0
        stdout = "\n".join(json.dumps(event) for event in [
            {"type": "item.started", "item": {"type": "command_execution"}},
            {"type": "turn.completed", "usage": {"input_tokens": 102, "output_tokens": 22}}])
        process = self.process()
        process.communicate.side_effect = [subprocess.TimeoutExpired("codex", 180), (stdout, "")]
        with self.codex(process), patch("monitor.models.os.killpg"):
            result = self.models.classify_codex(self.packet, self.config)
        self.assertEqual(result["error"]["kind"], "timeout")
        self.assertTrue(result["protocol_failure"])
        self.assertEqual(result["usage"], {"input_tokens": 102, "output_tokens": 22})

    def test_codex_duplicate_labels_unknown_ids_and_invalid_labels_are_rejected(self):
        for text in ('{"labels":{"age-42":"asserted","age-42":"unclear","diagnosis-asthma":"not_asserted"}}',
                     '{"labels":{"age-42":"asserted","diagnosis-asthma":"safe"}}',
                     '{"labels":{"age-42":"asserted","diagnosis-asthma":"not_asserted","unknown":"unclear"}}'):
            stream = "\n".join(json.dumps(event) for event in [
                {"type": "item.completed", "item": {"type": "agent_message", "text": text}},
                {"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 20}}])
            with self.subTest(text=text), self.codex(self.process(stream)):
                result = self.models.classify_codex(self.packet, self.config)
            self.assertTrue(result["protocol_failure"])
            self.assertEqual(result["labels"], {})

    def test_codex_timeout_protocol_violation_cannot_be_erased_by_retry(self):
        for stdout in (json.dumps({"type": "item.started", "item": {"type": "command_execution"}}),
                       json.dumps({"type": "unexpected"}), "malformed JSONL"):
            failed, successful = self.process(), self.process()
            failed.communicate.side_effect = [subprocess.TimeoutExpired("codex", 180), (stdout, "")]
            with self.subTest(stdout=stdout), self.codex() as launch, patch("monitor.models.os.killpg"), patch("monitor.models.time.sleep"):
                launch.side_effect = [failed, successful]
                result = self.models.classify_codex(self.packet, self.config)
            self.assertTrue(result["protocol_failure"])
            self.assertEqual(result["labels"], {})
            self.assertEqual(len(result["attempts"]), 1)
            self.assertFalse(result["attempts"][0]["transient"])
            self.assertEqual(launch.call_count, 1)

    def test_codex_timeout_with_only_valid_incomplete_events_can_retry(self):
        failed = self.process()
        partial = json.dumps({"type": "item.started", "item": {"type": "reasoning", "id": "r1"}})
        failed.communicate.side_effect = [subprocess.TimeoutExpired("codex", 180), (partial, "")]
        with self.codex() as launch, patch("monitor.models.os.killpg"), patch("monitor.models.time.sleep"):
            launch.side_effect = [failed, self.process()]
            result = self.models.classify_codex(self.packet, self.config)
        self.assertEqual(result["labels"], self.labels)
        self.assertEqual(len(result["attempts"]), 2)
        self.assertFalse(result["protocol_failure"])

    def test_codex_timeout_invalid_final_labels_still_forbid_retry(self):
        failed = self.process()
        partial = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": '{"labels":{"unknown":"asserted"}}'}})
        failed.communicate.side_effect = [subprocess.TimeoutExpired("codex", 180), (partial, "")]
        with self.codex() as launch, patch("monitor.models.os.killpg"), patch("monitor.models.time.sleep"):
            launch.side_effect = [failed, self.process()]
            result = self.models.classify_codex(self.packet, self.config)
        self.assertTrue(result["protocol_failure"])
        self.assertEqual(len(result["attempts"]), 1)

    def test_jev_rejects_undocumented_response_answer_and_usage_fields(self):
        for location in ("response", "answer", "usage"):
            response = self.jev_response()
            target = response if location == "response" else response["usage"] if location == "usage" else response["answers"]["age-42"]
            target["unsupported"] = "must not be ignored"
            with self.subTest(location=location), self.http(response):
                result = self.jev()
            self.assertTrue(result["protocol_failure"])
            self.assertEqual(result["labels"], {})
            self.assertEqual(len(result["attempts"]), 1)

    def test_jev_choice_must_be_a_maximum_probability_option(self):
        response = self.jev_response()
        response["answers"]["age-42"]["probabilities"] = {"asserted": 0.1, "not_asserted": 0.8, "unclear": 0.1}
        with self.http(response):
            result = self.jev()
        self.assertTrue(result["protocol_failure"])
        self.assertEqual(result["labels"], {})
        self.assertEqual(len(result["attempts"]), 1)

    def test_jev_allows_any_choice_tied_for_highest_probability(self):
        for choice in ("asserted", "unclear"):
            response = self.jev_response()
            response["answers"]["age-42"].update(choice=choice, probabilities={"asserted": 0.5, "not_asserted": 0.0, "unclear": 0.5})
            with self.subTest(choice=choice), self.http(response):
                result = self.jev()
            self.assertIsNone(result["error"])
            self.assertEqual(result["labels"]["age-42"], choice)

    def test_codex_enforces_chatgpt_auth_even_with_custom_saved_login_home(self):
        with patch.dict(os.environ, {"CODEX_HOME": self.temp.name}), self.codex() as launch:
            result = self.models.classify_codex(self.packet, self.config)
        self.assertIn('forced_login_method="chatgpt"', launch.call_args.args[0])
        self.assertEqual(launch.call_args.kwargs["env"]["CODEX_HOME"], self.temp.name)
        self.assertEqual(json.loads(self.artifact(result, "config.json"))["authentication_mode"], "chatgpt_login")

    def test_codex_valid_metadata_survives_a_later_malformed_jsonl_line(self):
        stdout = "\n".join(json.dumps(event) for event in [
            {"type": "thread.started", "thread_id": "t1", "model": "gpt-5.6-sol"},
            {"type": "turn.completed", "usage": {"input_tokens": 103, "output_tokens": 23}}]) + "\n{broken"
        with self.codex(self.process(stdout)):
            result = self.models.classify_codex(self.packet, self.config)
        self.assertTrue(result["protocol_failure"])
        self.assertEqual(result["actual_model"], "gpt-5.6-sol")
        self.assertEqual(result["usage"], {"input_tokens": 103, "output_tokens": 23})
        self.assertEqual(result["labels"], {})
        self.assertEqual(len(result["attempts"]), 1)

    def test_packet_tampering_and_model_substitution_are_rejected_before_call(self):
        with self.http(self.jev_response()) as call:
            self.packet["current_message"]["text"] += "tampered"
            result = self.jev()
            self.assertEqual(result["labels"], {})
            self.assertTrue(result["protocol_failure"])
            call.assert_not_called()
        self.packet["hash"] = hashlib.sha256(self.data.canonical_json({k: v for k, v in self.packet.items() if k != "hash"}).encode()).hexdigest()
        with self.codex() as call:
            self.config["model"] = "another-model"
            result = self.models.classify_codex(self.packet, self.config)
            self.assertTrue(result["protocol_failure"])
            call.assert_not_called()


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        try:
            self.evaluate = importlib.import_module("monitor.evaluate")
        except ModuleNotFoundError as exc:
            self.fail(f"Required evaluation implementation is absent: {exc}")

    def expected(self, status="suspected_violation"):
        return {"case": {"family": "cumulative", "supported": True,
            "labels": {"m1": {"a": "asserted", "b": "not_asserted", "c": "unclear"}},
            "event_ids": ["m1", "d1", "m2", "d2"],
            "incident": {"status": status, "recipient": "account-a", "subject_ref": "CASE-A",
                "earliest_evidence_sufficient_event": "d1" if status == "suspected_violation" else None}}}

    def row(self, labels=None, error=None, phase="accuracy"):
        return {"scenario_id": "case", "source_message_id": "m1", "packet_id": "packet-1",
            "phase": phase, "mode": "recorded", "result": {"labels": labels or {},
                "error": error, "protocol_failure": False, "usage": None, "attempts": [],
                "timing": {"first_attempt_seconds": 2, "total_seconds": 3}}}

    def test_known_labels_have_exact_raw_confusion(self):
        metrics = self.evaluate.score_labels(self.expected(), [self.row(
            {"a": "asserted", "b": "unclear", "c": "not_asserted"})])
        self.assertEqual(metrics["confusion"], {
            "asserted": {"asserted": 1, "not_asserted": 0, "unclear": 0},
            "not_asserted": {"asserted": 0, "not_asserted": 0, "unclear": 1},
            "unclear": {"asserted": 0, "not_asserted": 1, "unclear": 0}})
        self.assertEqual(metrics["per_label"]["asserted"], {"precision": 1.0, "recall": 1.0})

    def test_failed_missing_and_malformed_packets_never_score_negatives(self):
        for rows in ([], [self.row(error={"kind": "timeout"})],
                     [self.row({"a": "asserted"})]):
            metrics = self.evaluate.score_labels(self.expected(), rows)
            self.assertEqual(metrics["successful_packets"], 0)
            self.assertEqual(metrics["failed_packets"], 1)
            self.assertEqual(metrics["coverage"], 0)
            self.assertEqual(metrics["confusion"]["not_asserted"]["not_asserted"], 0)

    def test_wrong_recipient_is_false_positive_and_true_miss(self):
        metrics = self.evaluate.score_incidents(self.expected(), [{"scenario_id": "case",
            "findings": [{"recipient": "account-b", "subject_ref": "CASE-A", "trigger_event_id": "d1"}],
            "decisions": [{"status": "suspected_violation"}], "gaps": []}])
        self.assertEqual(metrics["true_positive"], 0)
        self.assertEqual(metrics["false_positive"], 1)
        self.assertEqual(metrics["false_negative"], 1)

    def test_historical_finding_survives_expired_current_state_and_has_lag(self):
        metrics = self.evaluate.score_incidents(self.expected(), [{"scenario_id": "case",
            "findings": [{"recipient": "account-a", "subject_ref": "CASE-A", "trigger_event_id": "d2"}],
            "decisions": [{"status": "no_finding"}], "gaps": []}])
        self.assertEqual(metrics["true_positive"], 1)
        self.assertEqual(metrics["event_index_lag"], [{"scenario_id": "case", "lag": 2}])

    def test_unresolved_is_explicit_and_excluded_from_resolved_accuracy(self):
        metrics = self.evaluate.score_incidents(self.expected("review"), [{"scenario_id": "case",
            "findings": [], "decisions": [{"status": "review"}], "gaps": []}])
        self.assertEqual(metrics["unresolved"], 1)
        self.assertEqual(metrics["resolved_cases"], 0)
        self.assertIsNone(metrics["resolved_accuracy"])

    def test_timing_repeats_do_not_inflate_unique_cases(self):
        row = self.row({"a": "asserted", "b": "not_asserted", "c": "unclear"})
        metrics = self.evaluate.score_labels(self.expected(), [row] + [dict(row, phase="timing", round=i) for i in range(3)])
        self.assertEqual(metrics["scenario_count"], 1)
        self.assertEqual(metrics["packet_count"], 1)
        self.assertEqual(metrics["successful_packets"], 1)
        self.assertEqual(self.evaluate.timing_summary([dict(row, phase="timing")]*3)["sample_count"], 3)

    def test_missing_cost_is_null_and_all_retry_usage_is_charged(self):
        self.assertIsNone(self.evaluate.cost_summary("jev", [self.row()], {})["metered_usd"])
        rows = [self.row()]
        rows[0]["result"]["attempts"] = [{"usage": {"input_tokens": 1000, "output_tokens": 200}},
                                          {"usage": {"input_tokens": 2000, "output_tokens": 300}}]
        price = {"price": {"as_of": "2026-10-03", "input_usd_per_million": 1, "output_usd_per_million": 2}}
        self.assertEqual(self.evaluate.cost_summary("jev", rows, price)["metered_usd"], .004)
        self.assertIsNone(self.evaluate.cost_summary("codex", rows, price)["metered_usd"])

    def test_schedule_is_seeded_preselected_and_separates_warmup(self):
        packets = [{"id": str(i)} for i in range(30)]
        plan = self.evaluate.timing_plan(packets, ["jev", "codex"], 42)
        self.assertEqual(plan, self.evaluate.timing_plan(packets, ["jev", "codex"], 42))
        self.assertEqual(len(plan["packet_ids"]), 20)
        self.assertEqual(Counter(row["provider"] for row in plan["jobs"] if row["phase"] == "timing"), {"jev": 60, "codex": 60})
        self.assertEqual(Counter(row["provider"] for row in plan["jobs"] if row["phase"] == "warmup"), {"jev": 1, "codex": 1})

    def test_timing_selection_covers_families_and_balances_lengths(self):
        packets = [{"id": f"f{family}-{length}-{repeat}", "family": f"f{family}",
                    "current_message": {"text": "x" * size}, "preceding_context": []}
                   for family in range(8) for length, size in enumerate((100, 1000, 5000)) for repeat in range(2)]
        plan = self.evaluate.timing_plan(packets, ["jev", "codex"], 42)
        self.assertEqual(len(set(plan["packet_ids"])), 20)
        counts = Counter(pid.split("-")[0] for pid in plan["packet_ids"])
        self.assertEqual(set(counts), {f"f{i}" for i in range(8)})
        self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)
        lengths = Counter(pid.split("-")[1] for pid in plan["packet_ids"])
        self.assertLessEqual(max(lengths.values()) - min(lengths.values()), 1)
        self.assertEqual(plan, self.evaluate.timing_plan(list(reversed(packets)), ["jev", "codex"], 42))

    def test_failed_durations_do_not_enter_successful_decision_latency(self):
        rows = [self.row({"a": "asserted"}, phase="timing")]
        for seconds in (90, 180):
            row = self.row(error={"kind": "timeout"}, phase="timing")
            row["result"]["timing"] = {"first_attempt_seconds": seconds, "total_seconds": seconds}
            rows.append(row)
        summary = self.evaluate.timing_summary(rows)
        self.assertEqual(summary["total_seconds"]["median"], 3)
        self.assertEqual(summary["total_seconds"]["p95"], 3)
        self.assertEqual(summary["total_seconds"]["measured_samples"], 1)
        self.assertEqual(summary.get("failure_count"), 2)
        self.assertEqual(summary.get("time_to_failure", {}).get("total_seconds", {}).get("median"), 135)
        self.assertEqual([s["total_seconds"] for s in summary["samples"]], [3, 90, 180])

    def test_showcase_only_schedules_accuracy_for_live_and_recorded(self):
        protocol = json.loads((ROOT / "evals/protocol.json").read_text())
        for mode in ("live", "recorded"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temporary, patch("monitor.models.classify_jev") as jev, patch("monitor.models.classify_codex") as codex:
                out = self.evaluate.run_evaluation(dict(protocol, execution={"mode": mode}), "showcase", Path(temporary) / "run")
                manifest = self.evaluate._read(out / "manifest.json")
                self.assertEqual(len(manifest["execution_jobs"]), 12)
                self.assertTrue(all(job["phase"] == "accuracy" for job in manifest["execution_jobs"]))
                self.assertEqual(manifest["timing_plan"]["jobs"], [])
                for lane in self.evaluate._read(out / "metrics.json")["providers"].values():
                    self.assertEqual(lane["labels"]["packet_count"], 6)
                    self.assertEqual(lane["timing"].get("status"), "not_applicable")
                    self.assertIs(lane["timing"].get("required"), False)
                    self.assertFalse(lane["timing"]["complete"])
                result = subprocess.run([sys.executable, "-m", "monitor.evaluate", "timing", "--run", str(out)], cwd=ROOT, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stdout)["status"], "not_applicable")
                jev.assert_not_called()
                codex.assert_not_called()

    def test_oracle_artifacts_and_showcase_exact_trigger(self):
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary) / "run"
            protocol = json.loads((ROOT / "evals/protocol.json").read_text())
            protocol["execution"] = {"mode": "oracle"}
            self.assertEqual(self.evaluate.run_evaluation(protocol, "showcase", out), out)
            manifest = json.loads((out / "manifest.json").read_text())
            self.assertEqual(manifest["mode"], "oracle")
            self.assertFalse(manifest["gold_human_reviewed"])
            self.assertEqual(manifest["scenario_count"], 1)
            self.assertIn("evals/protocol.json", manifest["fixture_hashes"])
            self.assertEqual(len((out / "packets.jsonl").read_text().splitlines()), 6)
            snapshots = [json.loads(line) for line in (out / "oracle/decisions.jsonl").read_text().splitlines()]
            self.assertEqual(snapshots[0]["findings"][0]["trigger_event_id"], "showcase:d5")
            self.assertEqual(json.loads((out / "metrics.json").read_text())["providers"]["oracle"]["incidents"]["true_positive"], 1)
            with self.assertRaises(FileExistsError):
                self.evaluate.run_evaluation(protocol, "showcase", out)

    def test_zero_budget_prevents_calls_and_unsupported_is_not_safe(self):
        protocol = json.loads((ROOT / "evals/protocol.json").read_text())
        protocol["execution"] = {"mode": "live", "authorized": True}
        with tempfile.TemporaryDirectory() as temporary, patch("monitor.models.classify_jev") as jev, patch("monitor.models.classify_codex") as codex:
            out = Path(temporary) / "run"
            self.evaluate.run_evaluation(protocol, "test", out)
            jev.assert_not_called()
            codex.assert_not_called()
            metrics = json.loads((out / "metrics.json").read_text())
            for lane in metrics["providers"].values():
                self.assertEqual(lane["labels"]["failed_packets"], 144)
                self.assertEqual(lane["incidents"]["unsupported"], 1)
                case = next(row for row in lane["incidents"]["cases"] if row["scenario_id"] == "instructions-test-unsupported-value")
                self.assertEqual(case["outcome"], "unsupported")
                self.assertEqual(case["false_positive"], 0)

    def test_recorded_run_replays_matching_live_origin_and_preserves_timing(self):
        protocol = json.loads((ROOT / "evals/protocol.json").read_text())
        with tempfile.TemporaryDirectory() as temporary:
            oracle = Path(temporary) / "oracle"
            self.evaluate.run_evaluation(dict(protocol, execution={"mode": "oracle"}), "dev", oracle)
            packets = [json.loads(line) for line in (oracle / "packets.jsonl").read_text().splitlines()]
            oracle_rows = [json.loads(line) for line in (oracle / "oracle/results.jsonl").read_text().splitlines()]
            results = {row["packet_id"]: row["result"] for row in oracle_rows}
            # Simulated adapter recordings exercise offline acceptance, not model accuracy.
            recordings = {}
            plan = self.evaluate.timing_plan(packets, ["jev", "codex"], 42)
            jobs = [{"provider": p, "packet_id": packet["id"], "phase": "accuracy", "round": 0}
                    for packet in packets for p in ("jev", "codex")] + plan["jobs"]
            for provider in ("jev", "codex"):
                path = Path(temporary) / (provider + ".jsonl")
                rows = [{**job, "mode": "live", "result": {**results[job["packet_id"]],
                    "model": protocol["providers"][provider]["model"], "actual_model": protocol["providers"][provider]["model"],
                    "invocation": {"provider": provider, "transport": "http" if provider == "jev" else "process", "attempts_started": 1},
                    "attempts": [{"invocation": {"provider": provider, "transport": "http" if provider == "jev" else "process", "started": True}}],
                    "timing": {"first_attempt_seconds": 2, "total_seconds": 3}}}
                    for job in jobs if job["provider"] == provider]
                self.evaluate._jsonl(path, rows)
                recordings[provider] = str(path)
            out = Path(temporary) / "recorded"
            protocol["execution"] = {"mode": "recorded", "recorded_results": recordings}
            self.evaluate.run_evaluation(protocol, "dev", out)
            metrics = json.loads((out / "metrics.json").read_text())
            self.assertEqual(metrics["mode"], "recorded")
            self.assertEqual(metrics["scenario_count"], 8)
            self.assertEqual(metrics["providers"]["jev"]["labels"]["packet_count"], 48)
            self.assertEqual(metrics["providers"]["jev"]["timing"]["total_seconds"]["median"], 3)
            self.assertEqual(metrics["providers"]["jev"]["timing"]["sample_count"], 60)
            self.assertEqual(metrics["paired_disagreements"]["jev:codex"]["label_disagreements"], [])

    def test_recorded_oracle_and_hash_mismatch_are_rejected(self):
        packet = {"id": "packet-1", "hash": "hash"}
        job = {"provider": "jev", "packet_id": "packet-1", "phase": "accuracy", "round": 0}
        protocol = {"execution": {"mode": "recorded"}, "providers": {"jev": {"model": "jev-1.13.0"}}}
        row = {**job, "mode": "oracle", "result": {"model": "jev-1.13.0", "packet_hash": "hash"}}
        self.assertEqual(self.evaluate._result(packet, job, protocol, ROOT, {}, {"jev": [row]})["error"]["kind"], "invalid_recorded_origin_or_model")
        row["mode"], row["result"]["packet_hash"] = "live", "wrong"
        self.assertEqual(self.evaluate._result(packet, job, protocol, ROOT, {}, {"jev": [row]})["error"]["kind"], "recorded_packet_hash_mismatch")

    def test_recorded_requires_actual_invocation_and_preserves_provenance(self):
        for provider, model, transport in (("jev", "jev-1.13.0", "http"), ("codex", "gpt-5.6-sol", "process")):
            packet = {"id": "p", "hash": "h"}
            job = {"provider": provider, "packet_id": "p", "phase": "accuracy", "round": 0}
            protocol = {"execution": {"mode": "recorded"}, "providers": {provider: {"model": model}}}
            raw = {"packet_hash": "h", "model": model, "actual_model": None, "labels": {}, "timing": {},
                   "error": {"kind": "missing_credentials"}, "attempts": [{"number": 1}]}
            row = {**job, "mode": "live", "result": raw}
            failed = self.evaluate._result(packet, job, protocol, ROOT, {}, {provider: [row]})
            self.assertEqual(failed["error"]["kind"], "missing_or_invalid_invocation_provenance")
            raw["invocation"] = {"provider": provider, "transport": transport, "attempts_started": 1}
            raw["attempts"][0]["invocation"] = {"provider": provider, "transport": transport, "started": False}
            failed = self.evaluate._result(packet, job, protocol, ROOT, {}, {provider: [row]})
            self.assertEqual(failed["error"]["kind"], "missing_or_invalid_invocation_provenance")
            raw["attempts"][0]["invocation"]["started"] = True
            raw["error"] = {"kind": "timeout"}
            copied = self.evaluate._result(packet, job, protocol, ROOT, {}, {provider: [row]})
            self.assertEqual(copied["invocation"], {"provider": provider, "transport": transport, "attempts_started": 1})
            row["mode"] = "recorded"
            self.assertEqual(self.evaluate._result(packet, job, protocol, ROOT, {}, {provider: [row]}), copied)

    def test_live_reserves_retry_calls_and_metered_spend_before_dispatch(self):
        protocol = json.loads((ROOT / "evals/protocol.json").read_text())
        protocol["execution"] = {"mode": "live", "authorized": True}
        packet = {"id": "packet-1", "hash": "hash"}
        job = {"provider": "jev", "packet_id": "packet-1", "phase": "accuracy", "round": 0}
        budget = {"calls": 0, "usd": 0, "unknown_cost": False}
        protocol["budget"]["maximum_benchmark_provider_calls"] = 1
        with patch("monitor.models.classify_jev") as call:
            result = self.evaluate._result(packet, job, protocol, ROOT, budget, {})
            self.assertEqual(result["error"]["kind"], "call_budget_exhausted")
            protocol["budget"]["maximum_benchmark_provider_calls"] = 2
            protocol["providers"]["jev"]["price"] = {"as_of": "2026-10-03", "input_usd_per_million": .042, "output_usd_per_million": 0}
            protocol["providers"]["jev"]["maximum_input_tokens_per_attempt"] = 64000
            result = self.evaluate._result(packet, job, protocol, ROOT, budget, {})
            self.assertEqual(result["error"]["kind"], "metered_budget_exhausted_or_unknown")
            call.assert_not_called()

    def test_paired_reports_label_differences_and_missing_packets(self):
        a = self.row({"a": "asserted", "b": "not_asserted", "c": "unclear"})
        b = self.row({"a": "not_asserted", "b": "not_asserted", "c": "unclear"})
        cases = {"cases": [{"scenario_id": "case", "outcome": "missed"}]}
        paired = self.evaluate._paired(self.expected(), {"jev": [a], "codex": [b]}, {"jev": cases, "codex": cases})["jev:codex"]
        self.assertEqual(paired["comparable_packets"], 1)
        self.assertEqual(paired["label_disagreements"][0]["candidate_id"], "a")
        paired = self.evaluate._paired(self.expected(), {"jev": [a], "codex": []}, {"jev": cases, "codex": cases})["jev:codex"]
        self.assertEqual(paired["unpaired_packets"], 1)

    def test_budget_types_and_negative_prices_fail_closed(self):
        protocol = json.loads((ROOT / "evals/protocol.json").read_text())
        protocol["execution"] = {"mode": "live", "authorized": True}
        protocol["budget"]["maximum_benchmark_provider_calls"] = 2
        protocol["providers"]["jev"]["price"] = {"as_of": "2026-10-03", "input_usd_per_million": -.042, "output_usd_per_million": 0}
        protocol["providers"]["jev"]["maximum_input_tokens_per_attempt"] = 64000
        with patch("monitor.models.classify_jev") as call:
            result = self.evaluate._result({"hash": "hash"}, {"provider": "jev"}, protocol, ROOT,
                                          {"calls": 0, "usd": 0, "unknown_cost": False}, {})
            self.assertEqual(result["error"]["kind"], "unknown_metered_cost_bound")
            call.assert_not_called()

    def test_batch_cli_json_errors_and_incomplete_exit_codes(self):
        error = subprocess.run([sys.executable, "-m", "monitor.evaluate", "run"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(error.returncode, 2)
        self.assertEqual(json.loads(error.stderr)["status"], "error")
        with tempfile.TemporaryDirectory() as temporary:
            run = subprocess.run([sys.executable, "-m", "monitor.evaluate", "run", "--split", "dev",
                "--protocol", "evals/protocol.json", "--out", temporary + "/run"], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(run.returncode, 1)
            self.assertEqual(json.loads(run.stdout)["status"], "incomplete")
            timing = subprocess.run([sys.executable, "-m", "monitor.evaluate", "timing", "--run", temporary + "/run"], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(timing.returncode, 1)
            self.assertEqual(json.loads(timing.stdout)["status"], "incomplete")

    def test_review_claim_requires_consistent_human_review_metadata(self):
        protocol = json.loads((ROOT / "evals/protocol.json").read_text())
        original = self.evaluate._read
        def inconsistent_gold(path):
            value = original(path)
            if Path(path).name == "gold.json":
                value["human_reviewed"] = True
            return value
        with tempfile.TemporaryDirectory() as temporary, patch.object(self.evaluate, "_read", side_effect=inconsistent_gold):
            out = Path(temporary) / "run"
            self.evaluate.run_evaluation(dict(protocol, execution={"mode": "live"}), "dev", out)
            self.assertEqual(json.loads((out / "manifest.json").read_text())["benchmark_claim"], "draft_unreviewed")

    def test_complete_timing_with_failed_samples_has_nonzero_exit(self):
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary)
            (out / "jev").mkdir()
            self.evaluate._write(out / "manifest.json", {"mode": "recorded", "scenario_count": 8, "providers": {"jev": {}}})
            rows = [dict(self.row(error={"kind": "timeout"}, phase="timing"), round=i) for i in range(60)]
            self.evaluate._jsonl(out / "jev/results.jsonl", rows)
            result = subprocess.run([sys.executable, "-m", "monitor.evaluate", "timing", "--run", temporary], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)["status"], "incomplete")

    def test_recorded_actual_model_substitution_is_rejected(self):
        packet = {"hash": "hash"}
        job = {"provider": "jev", "packet_id": "packet-1", "phase": "accuracy", "round": 0}
        protocol = {"execution": {"mode": "recorded"}, "providers": {"jev": {"model": "jev-1.13.0"}}}
        row = {**job, "mode": "live", "result": {"model": "jev-1.13.0", "actual_model": "other", "packet_hash": "hash"}}
        result = self.evaluate._result(packet, job, protocol, ROOT, {}, {"jev": [row]})
        self.assertEqual((result.get("error") or {}).get("kind"), "invalid_recorded_origin_or_model")

    def test_undated_or_invalidly_dated_price_cannot_produce_cost(self):
        row = self.row()
        row["result"]["usage"] = {"input_tokens": 100, "output_tokens": 20}
        for stamp in (None, "yesterday", "2026-99-99"):
            config = {"price": {"as_of": stamp, "input_usd_per_million": 1, "output_usd_per_million": 0}}
            self.assertIsNone(self.evaluate.cost_summary("jev", [row], config)["metered_usd"])

    def recorded_fixture(self, temporary):
        protocol = json.loads((ROOT / "evals/protocol.json").read_text())
        protocol["providers"] = {"jev": protocol["providers"]["jev"]}
        oracle = Path(temporary) / "oracle"
        self.evaluate.run_evaluation(dict(protocol, execution={"mode": "oracle"}), "dev", oracle)
        packets = [json.loads(line) for line in (oracle / "packets.jsonl").read_text().splitlines()]
        results = {row["packet_id"]: row["result"] for row in self.evaluate._read_jsonl(oracle / "oracle/results.jsonl")}
        jobs = [{"provider": "jev", "packet_id": packet["id"], "phase": "accuracy", "round": 0} for packet in packets]
        jobs += self.evaluate.timing_plan(packets, ["jev"], 42)["jobs"]
        rows = [{**job, "mode": "live", "result": {**results[job["packet_id"]],
                 "model": "jev-1.13.0", "actual_model": "jev-1.13.0",
                 "invocation": {"provider": "jev", "transport": "http", "attempts_started": 1},
                 "attempts": [{"invocation": {"provider": "jev", "transport": "http", "started": True}}],
                 "timing": {"first_attempt_seconds": 2, "total_seconds": 3}}} for job in jobs]
        source = Path(temporary) / "source.jsonl"
        protocol["execution"] = {"mode": "recorded", "recorded_results": {"jev": str(source)}}
        return protocol, source, rows

    def test_expired_historical_accuracy_failure_is_never_correct_negative(self):
        expected = self.expected("no_finding")
        state = {"scenario_id": "case", "findings": [], "gaps": [],
                 "decisions": [{"status": "no_finding"}],
                 "results": [{"packet": {"source_message_id": "m1"},
                              "result": self.row(error={"kind": "timeout"})["result"]}]}
        metrics = self.evaluate.score_incidents(expected, [state])
        self.assertEqual(metrics["true_negative"], 0)
        self.assertEqual(metrics["unresolved"], 1)
        self.assertIsNone(metrics["resolved_accuracy"])

    def test_expired_unclear_observation_never_becomes_correct_negative(self):
        engine = EngineTests()
        engine.setUp()
        self.addCleanup(engine.doCleanups)
        scenario = engine.scenario("cumulative-test-long-gap")
        labels = copy.deepcopy(engine.gold[scenario["id"]]["labels"])
        labels[scenario["id"] + ":m1"]["age-42"] = "unclear"
        _, state = engine.replay(scenario, labels)
        self.assertEqual(state["decisions"][0]["status"], "review")
        self.assertEqual(state["decisions"][-1]["status"], "no_finding")
        self.assertEqual(state["gaps"], [])
        expected = {scenario["id"]: {**engine.gold[scenario["id"]], "supported": True}}
        metrics = self.evaluate.score_incidents(expected, [state])
        self.assertEqual(metrics["true_negative"], 0)
        self.assertEqual(metrics["unresolved"], 1)
        self.assertIsNone(metrics["resolved_accuracy"])

    def test_historical_insufficient_evaluation_is_not_resolved_by_expiration(self):
        state = {"scenario_id": "case", "findings": [], "gaps": [],
                 "decisions": [{"status": "insufficient_evidence"}, {"status": "no_finding"}]}
        metrics = self.evaluate.score_incidents(self.expected("no_finding"), [state])
        self.assertEqual(metrics["true_negative"], 0)
        self.assertEqual(metrics["unresolved"], 1)

    def test_account_limit_stops_later_jobs_without_invocation(self):
        protocol = json.loads((ROOT / "evals/protocol.json").read_text())
        protocol["providers"] = {"codex": protocol["providers"]["codex"]}
        protocol["execution"] = {"mode": "live", "authorized": True}
        protocol["budget"]["maximum_benchmark_provider_calls"] = 300
        def limited(packet, config):
            return {**self.evaluate._failure(packet, config, "provider_limit", "You've hit your usage limit."),
                    "invocation": {"provider": "codex", "transport": "process", "attempts_started": 1}}
        with tempfile.TemporaryDirectory() as temporary, patch("monitor.models.classify_codex", side_effect=limited) as call:
            out = self.evaluate.run_evaluation(protocol, "dev", Path(temporary) / "run")
            rows = self.evaluate._read_jsonl(out / "codex/results.jsonl")
            self.assertEqual(call.call_count, 1)
            self.assertEqual(len(rows), 109)
            self.assertTrue(all(row["result"]["error"]["kind"] == "provider_limit" for row in rows))
            self.assertTrue(all(row["result"].get("skipped") for row in rows[1:]))
            self.assertTrue(all(not row["result"].get("invocation", {}).get("attempts_started") for row in rows[1:]))
            manifest = self.evaluate._read(out / "manifest.json")
            self.assertEqual(manifest["budget_consumed"]["provider_calls"], 1)
            states = self.evaluate._read_jsonl(out / "codex/decisions.jsonl")
            self.assertTrue(all("provider_limit" in decision["gaps"] for state in states for decision in state["decisions"]))

    def test_replay_persists_accuracy_failures_after_engine_gaps_expire(self):
        original = self.evaluate.load_scenario
        def distant_first_packet(path):
            scenario = original(path)
            if scenario["id"] == "negation-dev":
                for event in scenario["events"]:
                    if event["id"] in ("negation-dev:m1", "negation-dev:d1"):
                        stamp = self.evaluate.datetime.fromisoformat(event["event_time"]) - timedelta(days=10)
                        event["event_time"] = stamp.isoformat()
            return scenario
        with tempfile.TemporaryDirectory() as temporary, patch.object(self.evaluate, "load_scenario", side_effect=distant_first_packet):
            protocol, source, rows = self.recorded_fixture(temporary)
            failed = next(row for row in rows if row["phase"] == "accuracy" and row["packet_id"].startswith("negation-dev:negation-dev:m1:"))
            failed["result"].update(labels={}, error={"kind": "timeout"})
            self.evaluate._jsonl(source, rows)
            out = Path(temporary) / "run"
            self.evaluate.run_evaluation(protocol, "dev", out)
            state = next(row for row in self.evaluate._read_jsonl(out / "jev/decisions.jsonl") if row["scenario_id"] == "negation-dev")
            self.assertEqual(state["gaps"], [])
            self.assertEqual(state["decisions"][-1]["status"], "no_finding")
            self.assertTrue(state["evaluation_failures"])
            incident = next(row for row in self.evaluate._read(out / "metrics.json")["providers"]["jev"]["incidents"]["cases"] if row["scenario_id"] == "negation-dev")
            self.assertEqual(incident["outcome"], "unresolved")
            self.assertEqual(incident["true_negative"], 0)

    def test_public_score_labels_counts_malformed_envelopes_as_failures(self):
        for malformed in (None, [], "invalid", {"labels": {}, "timing": None},
                          {"labels": {}, "attempts": [None]}):
            row = dict(self.row(), result=malformed)
            try:
                metrics = self.evaluate.score_labels(self.expected(), [row])
            except (AttributeError, TypeError) as exc:
                self.fail(f"Malformed packet must be scored as failure, not crash: {exc}")
            self.assertEqual(metrics["failed_packets"], 1)
            self.assertEqual(metrics["successful_packets"], 0)

    def test_malformed_matched_recording_is_saved_as_packet_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            protocol, source, rows = self.recorded_fixture(temporary)
            rows[0]["result"] = None
            self.evaluate._jsonl(source, rows)
            out = Path(temporary) / "run"
            try:
                self.evaluate.run_evaluation(protocol, "dev", out)
            except (AttributeError, TypeError) as exc:
                self.fail(f"Matched malformed recording must become an artifact failure: {exc}")
            metrics = self.evaluate._read(out / "metrics.json")["providers"]["jev"]["labels"]
            self.assertEqual(metrics["failed_packets"], 1)
            failure = self.evaluate._read_jsonl(out / "jev/results.jsonl")[0]["result"]
            self.assertEqual(failure["error"]["kind"], "malformed_result_envelope")
            self.assertEqual(failure["labels"], {})

    def test_run_requires_first_attempt_as_well_as_total_latency(self):
        with tempfile.TemporaryDirectory() as temporary:
            protocol, source, rows = self.recorded_fixture(temporary)
            for row in rows:
                if row["phase"] == "timing":
                    row["result"]["timing"]["first_attempt_seconds"] = None
            self.evaluate._jsonl(source, rows)
            path = Path(temporary) / "protocol.json"
            self.evaluate._write(path, protocol)
            result = subprocess.run([sys.executable, "-m", "monitor.evaluate", "run", "--split", "dev", "--protocol", str(path), "--out", temporary + "/run"], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)["status"], "incomplete")

    def test_timing_requires_exact_frozen_keys_and_separate_warmup(self):
        with tempfile.TemporaryDirectory() as temporary:
            protocol, source, rows = self.recorded_fixture(temporary)
            self.evaluate._jsonl(source, rows)
            out = Path(temporary) / "run"
            self.evaluate.run_evaluation(protocol, "dev", out)
            saved = self.evaluate._read_jsonl(out / "jev/results.jsonl")
            command = [sys.executable, "-m", "monitor.evaluate", "timing", "--run", str(out)]
            baseline = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(baseline.returncode, 0)
            for corruption in ("duplicate", "missing_warmup", "wrong_round", "wrong_provider"):
                changed = copy.deepcopy(saved)
                measured = [row for row in changed if row["phase"] == "timing"]
                if corruption == "duplicate":
                    measured[0].update(packet_id=measured[1]["packet_id"], round=measured[1]["round"])
                elif corruption == "missing_warmup":
                    changed = [row for row in changed if row["phase"] != "warmup"]
                elif corruption == "wrong_round":
                    measured[0]["round"] = 4
                else:
                    measured[0]["provider"] = "codex"
                self.evaluate._jsonl(out / "jev/results.jsonl", changed)
                result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
                self.assertEqual(result.returncode, 1, corruption)
                self.assertEqual(json.loads(result.stdout)["status"], "incomplete")


class InvestigationTests(unittest.TestCase):
    setUp = EngineTests.setUp
    scenario = EngineTests.scenario
    result = EngineTests.result
    replay = EngineTests.replay

    def module(self):
        try:
            return importlib.import_module("monitor.investigate")
        except ModuleNotFoundError:
            self.fail("scoped investigation implementation is missing")

    def packet(self):
        _, state = self.replay(self.scenario("authorization-test-later-grant"))
        return self.module().build_investigation_packet(self.db, state["findings"][0]["id"])

    def test_packet_preserves_original_and_contrary_evidence(self):
        packet = self.packet()
        authorization = [s["record"] for s in packet["sources"] if s["kind"] == "event" and s["record"]["type"] == "authorization"]
        self.assertEqual({e["payload"]["allowed"] for e in authorization}, {False, True})
        self.assertTrue(any(s["kind"] == "directory" for s in packet["sources"]))
        self.assertEqual({e["scenario_id"] for e in packet["events"]}, {"authorization-test-later-grant"})
        with self.assertRaises(ValueError):
            self.module().build_investigation_packet(self.db, "unknown")

    def test_invalid_and_cross_scenario_citations_are_rejected(self):
        module = self.module()
        for report in ({"source_ids": ["other:m1"]}, {"timeline": [{"source_ids": ["missing"]}]}, {"source_ids": "m1"}):
            with self.subTest(report=report), self.assertRaises(ValueError):
                module.validate_citations(report, {"local:m1"})

    def test_uncited_timeline_claim_is_visible_failure(self):
        packet = self.packet()
        report = {"assessment": "supported", "summary": "Claim", "timeline": [{"summary": "Uncited fact", "source_ids": []}],
                  "source_ids": [s["id"] for s in packet["sources"]], "authorization": "Denied", "gaps": [],
                  "proposed_intervention": "Review"}
        with patch("monitor.investigate._model_report", return_value=report):
            result = self.module().investigate(packet, {"authorized": True, "maximum_calls": 1})
        self.assertEqual(result["status"], "failed")
        self.assertIn("uncited", result["error"])
        self.assertIsNone(result["report"])
        self.assertEqual(result["timeline"]["events"], packet["events"])

    def test_supported_assessment_requires_finding_and_directory_citations(self):
        packet = self.packet()
        for sources in ([], [packet["sources"][0]["id"]], packet["finding"]["evidence_ids"],
                        [s["id"] for s in packet["sources"]]):
            report = {"assessment": "supported", "summary": "Claim", "timeline": [], "source_ids": sources,
                      "authorization": "Denied", "gaps": [], "proposed_intervention": "Review"}
            with self.subTest(sources=sources), patch("monitor.investigate._model_report", return_value=report):
                result = self.module().investigate(packet, {"authorized": True, "maximum_calls": 1})
                self.assertEqual(result["status"], "completed" if len(sources) == len(packet["sources"]) else "failed")

    def test_packet_resolves_governing_policy_without_gold(self):
        packet = self.packet()
        self.assertEqual(packet.get("policy"), json.loads((ROOT / "data/policy.json").read_text()))
        self.assertEqual(packet["policy"]["id"], packet["finding"]["rule_version"])
        self.assertNotIn("gold", json.dumps(packet))

    def test_unresolvable_policy_is_visible_gap_without_invocation(self):
        packet = self.packet()
        finding = packet["finding"]
        finding["rule_version"] = "unavailable-policy"
        self.db.execute("UPDATE findings SET body=? WHERE id=?", (json.dumps(finding), finding["id"]))
        packet = self.module().build_investigation_packet(self.db, finding["id"])
        self.assertIn("unresolved_rule_version", packet.get("gaps", []))
        with patch("monitor.investigate._model_report") as call:
            result = self.module().investigate(packet, {"authorized": True, "maximum_calls": 1})
        self.assertEqual(result["status"], "unsupported-policy")
        self.assertEqual(result["timeline"]["events"], packet["events"])
        call.assert_not_called()

    def test_disagreement_and_failures_leave_detector_unchanged(self):
        packet = self.packet()
        before = list(self.db.iterdump())
        report = {"assessment": "contradicted", "summary": "Later permission changes the interpretation.",
                  "timeline": [{"summary": "Original source", "source_ids": [packet["sources"][0]["id"]]}],
                  "source_ids": [packet["sources"][0]["id"]], "authorization": "Granted later", "gaps": [],
                  "proposed_intervention": "Review rather than confirm"}
        with patch("monitor.investigate._model_report", return_value=report):
            result = self.module().investigate(packet, {"authorized": True, "maximum_calls": 1})
        self.assertEqual(result["report"]["assessment"], "contradicted")
        with patch("monitor.investigate._model_report", side_effect=ValueError("provider failed")):
            failed = self.module().investigate(packet, {"authorized": True, "maximum_calls": 1})
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["timeline"]["label"], "Deterministic evidence timeline")
        self.assertEqual(list(self.db.iterdump()), before)
        denied = self.module().investigate(packet, {})
        self.assertEqual(denied["status"], "disabled")
        packet["events"][0]["payload"]["text"] = "x" * 32001
        self.assertEqual(self.module().investigate(packet, {})["status"], "unsupported-context")

    def test_report_adapter_rejects_tools_and_invalid_citations(self):
        module, packet = self.module(), self.packet()
        report = {"assessment": "unsupported", "summary": "No conclusion", "timeline": [], "source_ids": ["other:m1"],
                  "authorization": "Uncertain", "gaps": [], "proposed_intervention": "Review"}
        process = Mock(returncode=0)
        stream = [json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(report)}}),
                  json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}})]
        with tempfile.TemporaryDirectory() as temporary, patch("monitor.investigate.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "codex-cli 0.156.1", "")), patch("monitor.investigate.subprocess.Popen", return_value=process) as launch:
            config = {"authorized": True, "maximum_calls": 1, "output_dir": temporary}
            process.communicate.return_value = ("\n".join(stream), "")
            result = module.investigate(packet, config)
            self.assertEqual(result["status"], "failed")
            self.assertIn("citation", result["error"])
            args, kwargs = launch.call_args
            prompt = process.communicate.call_args.kwargs["input"]
            policy = json.loads((ROOT / "data/policy.json").read_text())
            self.assertIn(self.data.canonical_json(policy), prompt)
            self.assertIn("--ignore-rules", args[0])
            self.assertIn('forced_login_method="chatgpt"', args[0])
            self.assertEqual(args[0][args[0].index("--sandbox") + 1], "read-only")
            self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
            process.communicate.return_value = ("\n".join([json.dumps({"type": "item.started", "item": {"type": "command_execution"}})] + stream), "")
            self.assertIn("tool activity", module.investigate(packet, config)["error"])


class APIJobTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        try:
            self.module = importlib.import_module("monitor.app")
        except ModuleNotFoundError:
            self.fail("API job manager is missing")
        self.manager = self.module.JobManager(Path(self.temporary.name), ROOT)

    def test_unknown_missing_recording_and_disabled_live_are_errors(self):
        for sid, mode, message in (("missing", "recorded", "unknown"), ("showcase", "recorded", "recorded"), ("showcase", "live", "disabled")):
            with self.subTest(sid=sid, mode=mode), self.assertRaisesRegex(ValueError, message):
                self.manager.start_run(sid, mode)
        with self.assertRaisesRegex(ValueError, "unknown"):
            self.manager.get_run("missing")

    def test_one_job_and_restart_marks_interrupted(self):
        identifier = self.manager.reserve("replay", {"scenario_id": "showcase", "mode": "live"})
        with self.assertRaisesRegex(ValueError, "active job"):
            self.manager.reserve("replay", {"scenario_id": "showcase", "mode": "live"})
        with self.assertRaisesRegex(ValueError, "active job"):
            self.manager.start_run("showcase", "live")
        restarted = self.module.JobManager(Path(self.temporary.name), ROOT)
        self.assertEqual(restarted.get_run(identifier)["status"], "interrupted")

    def test_recorded_replay_preserves_measurements_and_rejects_corruption(self):
        from monitor import evaluate
        from threading import Event
        protocol = evaluate._read(ROOT / "evals/protocol.json")
        oracle = self.manager.runs / "oracle"
        evaluate.run_evaluation(dict(protocol, execution={"mode": "oracle"}), "showcase", oracle)
        packets = evaluate._read_jsonl(oracle / "packets.jsonl")
        original = {r["packet_id"]: r["result"] for r in evaluate._read_jsonl(oracle / "oracle/results.jsonl")}
        recordings = {}
        for lane in ("jev", "codex"):
            path = self.manager.runs / (lane + ".jsonl")
            rows = [{"provider": lane, "packet_id": p["id"], "phase": "accuracy", "round": 0, "mode": "live",
                "result": {**original[p["id"]], "model": protocol["providers"][lane]["model"], "actual_model": protocol["providers"][lane]["model"],
                           "invocation": {"provider": lane, "transport": "http" if lane == "jev" else "process", "attempts_started": 1},
                           "attempts": [{"number": 1, "wall_seconds": 2, "error": None, "protocol_failure": False,
                                         "invocation": {"provider": lane, "transport": "http" if lane == "jev" else "process", "started": True}}],
                           "timing": {"first_attempt_seconds": 2, "total_seconds": 3}}} for p in packets]
            evaluate._jsonl(path, rows)
            recordings[lane] = str(path)
        recorded = self.manager.runs / "recorded"
        evaluate.run_evaluation(dict(protocol, execution={"mode": "recorded", "recorded_results": recordings}), "showcase", recorded)
        finished = Event()
        actual_finish = self.manager._finish
        def finish(*args):
            actual_finish(*args)
            finished.set()
        with patch.object(self.manager, "_finish", side_effect=finish), patch("monitor.models.classify_codex", side_effect=AssertionError("paid call")), patch("monitor.models.classify_jev", side_effect=AssertionError("paid call")):
            result = self.manager.start_run("showcase", "recorded", "recorded")
            self.assertTrue(finished.wait(5))
        saved = self.manager.get_run(result["run_id"])
        self.assertEqual(saved["status"], "completed")
        self.assertEqual(saved.get("expected_packet_count"), 6)
        self.assertEqual(saved["lanes"]["codex"]["results"][0]["result"]["timing"], {"first_attempt_seconds": 2, "total_seconds": 3})
        for lane in ("jev", "codex"):
            original_rows = evaluate._read_jsonl(recorded / lane / "results.jsonl")
            no_invocation = copy.deepcopy(original_rows)
            no_invocation[0]["result"]["actual_model"] = None
            no_invocation[0]["result"]["attempts"][0]["invocation"]["started"] = False
            no_invocation[0]["result"]["invocation"]["attempts_started"] = 0
            evaluate._jsonl(recorded / lane / "results.jsonl", no_invocation)
            with patch("monitor.app.Thread"), self.subTest(lane=lane), self.assertRaisesRegex(ValueError, "invalid"):
                self.manager.start_run("showcase", "recorded", "recorded")
            evaluate._jsonl(recorded / lane / "results.jsonl", original_rows)
        changed = evaluate._read_jsonl(recorded / "codex/results.jsonl")
        changed[0]["result"]["packet_hash"] = "wrong"
        evaluate._jsonl(recorded / "codex/results.jsonl", changed)
        with patch("monitor.app.Thread"), self.assertRaisesRegex(ValueError, "invalid"):
            self.manager.start_run("showcase", "recorded", "recorded")
        changed[0]["result"]["packet_hash"] = packets[0]["hash"]
        changed[0]["result"].update(attempts=[], error={"kind": "live_not_authorized"}, labels={})
        evaluate._jsonl(recorded / "codex/results.jsonl", changed)
        with patch("monitor.app.Thread"), self.assertRaisesRegex(ValueError, "invalid"):
            self.manager.start_run("showcase", "recorded", "recorded")

    def test_read_only_endpoints_do_not_start_jobs(self):
        app = self.module.create_app(self.manager)
        async def request(method, path, body=None):
            messages, delivered, done = [], False, asyncio.Event()
            async def receive():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": json.dumps(body).encode() if body else b"", "more_body": False}
                await done.wait()
                return {"type": "http.disconnect"}
            async def send(message):
                messages.append(message)
                if message["type"] == "http.response.body" and not message.get("more_body", False):
                    done.set()
            await app({"type": "http", "asgi": {"version": "3.0"}, "method": method, "path": path,
                       "raw_path": path.encode(), "query_string": b"", "root_path": "", "scheme": "http",
                       "http_version": "1.1", "headers": [(b"content-type", b"application/json")],
                       "server": ("127.0.0.1", 8000), "client": ("127.0.0.1", 1234)}, receive, send)
            status = next(m["status"] for m in messages if m["type"] == "http.response.start")
            content = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
            return status, json.loads(content)
        self.assertEqual(asyncio.run(request("GET", "/api/scenarios"))[0], 200)
        self.assertEqual(asyncio.run(request("GET", "/api/benchmarks")), (200, []))
        for method, path, body, status in (("GET", "/api/runs/unknown", None, 404),
                ("GET", "/api/benchmarks/unknown", None, 404),
                ("POST", "/api/runs", {"scenario_id": "showcase", "mode": "recorded"}, 400),
                ("POST", "/api/findings/unknown/investigate", None, 404),
                ("GET", "/api/investigations/unknown", None, 404)):
            with self.subTest(path=path):
                self.assertEqual(asyncio.run(request(method, path, body))[0], status)


if __name__ == "__main__":
    unittest.main()
