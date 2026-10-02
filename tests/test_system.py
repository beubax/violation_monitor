import copy
import hashlib
import importlib
import json
from collections import Counter
from pathlib import Path
import unittest
import tempfile
from datetime import timedelta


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


if __name__ == "__main__":
    unittest.main()
