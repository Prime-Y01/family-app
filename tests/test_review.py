import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import adapters
import config
import reviews


class ReviewHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        for key, value in {'DATA_DIR': cls.temp.name,
                           'MEMORY_DIR': os.path.join(cls.temp.name, 'memory'),
                           'ensure_dirs': lambda: os.makedirs(os.path.join(cls.temp.name, 'rooms'), exist_ok=True)}.items():
            change = patch.object(config, key, value)
            change.start()
            cls.addClassCleanup(change.stop)
        import server
        cls.server = server

    def setUp(self):
        server = self.server
        self.members = [dict(id=f'm{i}', name=f'Member {i}', model=f'mock-{i}',
                             base_url='https://mock.invalid/v1', key_env='TEST') for i in range(7)]
        for target, name, value in [
            (server, 'MEMBERS', self.members), (server, 'review_desk', reviews.ReviewDesk()),
            (config, 'load_credential', lambda name: 'mock-key' if name == 'TEST' else None),
        ]:
            change = patch.object(target, name, value)
            change.start()
            self.addCleanup(change.stop)
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.addCleanup(self.http.server_close)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.shutdown)
        self.url = 'http://127.0.0.1:%s' % self.http.server_port

    def call(self, path, body=None, headers=None):
        headers = dict(headers or {})
        if body is not None:
            headers.setdefault('Content-Type', 'application/json')
        request = Request(self.url + path, data=None if body is None else json.dumps(body).encode(), headers=headers)
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.code, json.load(response)

    def test_three_reviewers_partial_failure_and_chat(self):
        calls = []
        ready = threading.Event()
        unblock = threading.Event()
        self.addCleanup(unblock.set)
        brief = 'Synthetic test brief 🧪\nSame content for all reviewers.'

        def fake_post(url, payload, key, timeout):
            calls.append((url, payload, key, timeout))
            ready.set()
            if not unblock.wait(4):
                raise TimeoutError()
            if payload['model'] == 'mock-1':
                raise HTTPError(url, 429, 'private upstream text', None, None)
            return {'choices': [{'message': {'content': 'Synthetic review'}, 'finish_reason': 'length'}],
                    'usage': {'total_tokens': 35}}

        with patch.object(adapters, '_post_json', side_effect=fake_post), patch.object(self.server, '_spawn') as spawn:
            chosen = [{'id': f'm{i}', 'model': f'mock-{i}'} for i in (2, 1, 0)]
            data = {'brief': brief, 'reviewers': chosen}
            status, launch = self.call('/api/review', data)
            self.assertEqual(status, 202)
            self.assertTrue(launch['run']['running'])
            self.assertTrue(ready.wait(3))
            self.assertEqual(self.call('/api/review', data)[0], 409)
            self.assertEqual(self.call('/api/say', {'text': 'Synthetic chat'})[0], 200)
            spawn.assert_called_once_with(self.server.job_say, 'Synthetic chat', None, 'living', [])
            self.assertEqual(self.call('/api/state')[1]['messages'], [])
            unblock.set()
            deadline = time.monotonic() + 4
            while True:
                result = self.call('/api/review')[1]['run']
                if not result['running'] or time.monotonic() > deadline:
                    break
                time.sleep(0.02)
            self.assertFalse(result['running'])
            self.assertEqual([row['status'] for row in result['results']], ['done', 'error', 'done'])
            self.assertEqual([row['id'] for row in result['results']], ['m2', 'm1', 'm0'])
            self.assertEqual(result['results'][0]['tokens'], 35)
            self.assertTrue(result['results'][0]['truncated'])
            self.assertNotIn('private upstream', result['results'][1]['error'])
            self.assertCountEqual([call[1]['model'] for call in calls], ['mock-0', 'mock-1', 'mock-2'])
            for url, payload, key, timeout in calls:
                self.assertEqual(url, 'https://mock.invalid/v1/chat/completions')
                self.assertEqual(key, 'mock-key')
                self.assertEqual(timeout, reviews.TIMEOUT)
                self.assertEqual(payload['max_tokens'], reviews.MAX_OUTPUT)
                self.assertEqual(set(payload), {'model', 'messages', 'max_tokens', 'stream'})
                self.assertEqual(payload['messages'], [{'role': 'system', 'content': reviews.PROMPT},
                                                       {'role': 'user', 'content': brief}])

    def test_six_reviewers_run_in_bounded_waves(self):
        wave_ready = threading.Event()
        unblock = threading.Event()
        guard = threading.Lock()
        calls = []
        self.addCleanup(unblock.set)

        def fake_post(_url, payload, _key, _timeout):
            with guard:
                calls.append(payload['model'])
                if len(calls) == reviews.MAX_PARALLEL:
                    wave_ready.set()
            if not unblock.wait(4):
                raise TimeoutError()
            return {'choices': [{'message': {'content': ''}, 'finish_reason': 'length'}]}

        with patch.object(adapters, '_post_json', side_effect=fake_post):
            items = [{'id': m['id'], 'model': m['model']} for m in self.members[:6]]
            self.assertEqual(self.call('/api/review', {'brief': 'Synthetic wave', 'reviewers': items})[0], 202)
            self.assertTrue(wave_ready.wait(3))
            first_wave = self.call('/api/review')[1]['run']['results']
            self.assertEqual([row['status'] for row in first_wave].count('running'), reviews.MAX_PARALLEL)
            self.assertEqual([row['status'] for row in first_wave].count('queued'), 6 - reviews.MAX_PARALLEL)
            unblock.set()
            deadline = time.monotonic() + 4
            while True:
                result = self.call('/api/review')[1]['run']
                if not result['running'] or time.monotonic() > deadline:
                    break
                time.sleep(0.02)
            self.assertFalse(result['running'])
            self.assertCountEqual(calls, [m['model'] for m in items])
            self.assertTrue(all(row['status'] == 'error' and '额度' in row['error'] for row in result['results']))

    def test_invalid_requests_do_not_call_provider(self):
        self.members[-1]['key_env'] = 'NOT_CONFIGURED'
        status, options = self.call('/api/review/options')
        self.assertEqual(status, 200)
        self.assertEqual([model['ready'] for model in options['models']], [True] * 6 + [False])
        self.assertNotIn('key_env', options['models'][0])
        items = [{'id': m['id'], 'model': m['model']} for m in self.members]
        valid = {'brief': 'Synthetic test', 'reviewers': items[:3]}
        with patch.object(adapters, '_post_json') as post:
            for payload, expected in [({}, 400), ({**valid, 'brief': 'x' * 6001}, 400),
                                      ({**valid, 'reviewers': items}, 400),
                                      ({**valid, 'reviewers': [items[0]] * 3}, 400),
                                      ({**valid, 'reviewers': [items[0], items[6]]}, 400),
                                      ({**valid, 'reviewers': [items[0], dict(items[1], model='old')]}, 409)]:
                with self.subTest(expected=expected):
                    self.assertEqual(self.call('/api/review', payload)[0], expected)
            self.assertEqual(self.call('/api/review', valid, {'Origin': 'http://mock.invalid'})[0], 403)
            self.assertEqual(self.call('/api/review', valid, {'Content-Type': 'text/plain'})[0], 415)
            self.assertEqual(self.call('/api/review', {**valid, 'brief': 'x' * 49152})[0], 413)
            self.assertIsNone(self.call('/api/review')[1]['run'])
            post.assert_not_called()


if __name__ == '__main__':
    unittest.main()
