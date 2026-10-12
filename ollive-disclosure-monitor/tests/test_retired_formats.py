"""Retired inputs fail closed before creating runs or reaching a provider."""
from pathlib import Path
import tempfile
import unittest

from monitor import data, evaluate, models

ROOT = Path(__file__).resolve().parents[1]


class RetiredFormatTests(unittest.TestCase):
    def test_archived_scenario_cannot_enter_runtime(self):
        with self.assertRaisesRegex(ValueError, 'unsupported scenario format'):
            data.load_scenario(ROOT / 'data/scenarios/showcase.json')

    def test_archived_protocol_cannot_create_run(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'run'
            with self.assertRaisesRegex(ValueError, 'unsupported protocol format'):
                evaluate.run_evaluation(evaluate._read(ROOT / 'evals/protocol.json'), 'showcase', output)
            self.assertFalse(output.exists())

    def test_legacy_decision_stage_is_rejected_before_transport(self):
        packet = {'candidates': [{'id': 'age-42', 'attribute': 'age', 'value': 42}],
                  'current_message': {'text': 'The person is 42.'}, 'preceding_context': []}
        packet['hash'] = models._digest(packet)
        request = {'stage': 'legacy', 'packet': packet, 'questions': [{
            'id': 'age-42', 'instructions': 'Classify this candidate.',
            'criteria': {'asserted': 'Asserted', 'not_asserted': 'Not asserted', 'unclear': 'Unclear'}}]}
        request['request_hash'] = models._digest(request)
        with self.assertRaisesRegex(ValueError, 'unsupported decision stage'):
            models._validate_request(request)


if __name__ == '__main__':
    unittest.main()
