"""Offline Modal result fixtures; no model inference or experiment runs."""
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request

from monitor import qwen, qwen_evaluate as runner

ORIGIN = 'https://fixture.modal.run'
HEADERS = {'Modal-Key': 'fixture-key', 'Modal-Secret': 'fixture-secret'}


def redirect(path='/v1/chat/completions', location=None, code=303):
    url = ORIGIN + path
    return HTTPError(url, code, 'fixture', {'Location': location or url + '?__modal_attempt_token=opaque'}, io.BytesIO())


def response(body):
    incoming = io.BytesIO(json.dumps(body).encode())
    incoming.status = 200
    return incoming


class ModalResultTests(unittest.TestCase):
    def call(self, outcomes):
        opener = SimpleNamespace(open=Mock(side_effect=outcomes))
        with patch.object(qwen, 'build_opener', return_value=opener):
            result = qwen.call_qwen(ORIGIN, {'model': 'qwen-base'}, proxy_headers=HEADERS, timeout=20)
        return result, opener.open.call_args_list

    def test_chat_posts_once_and_retrieves_only_original_result_with_get(self):
        result, calls = self.call([redirect(), response({'fixture': 'completed'})])
        self.assertEqual(result['status'], 'completed')
        self.assertEqual([c.args[0].get_method() for c in calls], ['POST', 'GET'])
        self.assertIsNone(calls[1].args[0].data)
        self.assertEqual(calls[1].args[0].get_header('Modal-secret'), HEADERS['Modal-Secret'])

    def test_inventory_uses_the_same_narrow_result_contract(self):
        opener = SimpleNamespace(open=Mock(side_effect=[redirect('/v1/models'), response({'data': [{'id': 'qwen-base'}, {'id': 'trace-examiner-v1'}]})]))
        with patch.object(qwen, 'build_opener', return_value=opener), patch.object(runner, 'build_opener', return_value=opener, create=True):
            self.assertEqual(runner._inventory(ORIGIN, HEADERS), ['qwen-base', 'trace-examiner-v1'])
        self.assertEqual([c.args[0].get_method() for c in opener.open.call_args_list], ['GET', 'GET'])

    def test_other_redirects_never_forward_credentials(self):
        unsafe = [
            ('https://other.modal.run/v1/chat/completions?__modal_attempt_token=opaque', 303),
            ('http://fixture.modal.run/v1/chat/completions?__modal_attempt_token=opaque', 303),
            ('https://fixture.modal.run:444/v1/chat/completions?__modal_attempt_token=opaque', 303),
            ('https://user@fixture.modal.run/v1/chat/completions?__modal_attempt_token=opaque', 303),
            (ORIGIN + '/credential-trap?__modal_attempt_token=opaque', 303),
            (ORIGIN + '/v1/chat/completions?__modal_attempt_token=opaque#fragment', 303),
            (ORIGIN + '/v1/chat/completions?__modal_attempt_token=', 303),
            (ORIGIN + '/v1/chat/completions?__modal_attempt_token=a&__modal_attempt_token=b', 303),
            (ORIGIN + '/v1/chat/completions?__modal_attempt_token=a&extra=b', 303),
            (ORIGIN + '/v1/chat/completions?other=a', 303),
            (ORIGIN + '/v1/chat/completions?__modal_attempt_token=fixture-secret', 303),
            (ORIGIN + '/v1/chat/completions?__modal_attempt_token=opaque', 302),
            (ORIGIN + '/v1/chat/completions?__modal_attempt_token=opaque', 307),
        ]
        for location, code in unsafe:
            with self.subTest(location=location, code=code):
                result, calls = self.call([redirect(location=location, code=code)])
                self.assertEqual(len(calls), 1)
                self.assertEqual(result['http_status'], code)
                self.assertNotIn(HEADERS['Modal-Secret'], json.dumps(result))

    def test_default_and_explicit_https_443_are_same_origin(self):
        result, calls = self.call([redirect(location='https://fixture.modal.run:443/v1/chat/completions?__modal_attempt_token=opaque'), response({'fixture': 'complete'})])
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(len(calls), 2)

    def test_explicit_zero_port_is_rejected_before_result_get(self):
        result, calls = self.call([redirect(location='https://fixture.modal.run:0/v1/chat/completions?__modal_attempt_token=opaque'), response({'fixture': 'must not reach'})])
        self.assertEqual(len(calls), 1)
        self.assertEqual(result['http_status'], 303)

    def test_five_result_gets_are_bounded_without_another_post(self):
        result, calls = self.call([redirect() for _ in range(6)])
        self.assertEqual([c.args[0].get_method() for c in calls], ['POST'] + ['GET'] * 5)
        self.assertEqual(result['http_status'], 303)

    def test_remaining_total_timeout_is_passed_to_result_get(self):
        opener = SimpleNamespace(open=Mock(side_effect=[redirect(), response({'fixture': 'complete'})]))
        with patch.object(qwen, 'build_opener', return_value=opener), patch.object(qwen.time, 'monotonic', side_effect=[100, 100, 104]):
            incoming = qwen._open_modal_result(Request(ORIGIN + '/v1/chat/completions', data=b'{}'), HEADERS, None, 10)
            incoming.close()
        self.assertEqual([c.kwargs['timeout'] for c in opener.open.call_args_list], [10, 6])

    def test_expired_total_deadline_stops_without_result_get(self):
        opener = SimpleNamespace(open=Mock(side_effect=[redirect()]))
        with patch.object(qwen, 'build_opener', return_value=opener), patch.object(qwen.time, 'monotonic', side_effect=[100, 100, 111]):
            with self.assertRaises(TimeoutError):
                qwen._open_modal_result(Request(ORIGIN + '/v1/chat/completions', data=b'{}'), HEADERS, None, 10)
        self.assertEqual(opener.open.call_count, 1)
