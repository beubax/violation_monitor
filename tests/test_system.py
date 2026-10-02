import copy
import hashlib
import importlib
import json
from collections import Counter
from pathlib import Path
import unittest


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


if __name__ == "__main__":
    unittest.main()
