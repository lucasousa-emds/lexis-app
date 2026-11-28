"""Tests for the dedicated Listening Auditory Queue (decoupled from Vocabulary)."""
import importlib.util
import json
import os
import pathlib
import tempfile
import threading
import unittest
import urllib.request

SOURCE = pathlib.Path(os.environ.get(
    'LEXIS_BACKEND_PATH',
    str(pathlib.Path(__file__).resolve().parents[1] / 'vocab_review_server.py'),
))
spec = importlib.util.spec_from_file_location('lexis_listening_queue_under_test', SOURCE)
backend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backend)


class ListeningQueueTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_queue_file = backend.LISTENING_QUEUE_FILE
        backend.LISTENING_QUEUE_FILE = os.path.join(self._tmp.name, 'listening_queue.json')
        backend.KNOWLEDGE_MAP = {'mapa_vocabulario': {}, 'estatisticas': {}}
        self.responses = []
        self.handler = object.__new__(backend.RequestHandler)
        self.handler.send_json = lambda data, code=200: self.responses.append((code, data))

    def tearDown(self):
        backend.LISTENING_QUEUE_FILE = self._orig_queue_file
        self._tmp.cleanup()

    def test_upsert_does_not_mutate_vocabulary_map(self):
        self.handler.handle_api_listening_queue_upsert({
            'sourceType': 'youtube',
            'sourceId': 'UF8uR6Z6KLc',
            'sourceTitle': 'Steve Jobs Stanford',
            'start': 25.8,
            'end': 30.1,
            'en': 'What do you want to do?',
            'pt': 'O que você quer fazer?',
        })
        code, res = self.responses[-1]
        self.assertEqual(code, 200)
        self.assertTrue(res['success'])
        self.assertEqual(res['activeCount'], 1)
        self.assertEqual(res['masteredCount'], 0)
        # Vocabulary map must remain completely untouched
        self.assertEqual(backend.KNOWLEDGE_MAP['mapa_vocabulario'], {})

    def test_attempt_records_independent_hits_without_auto_mastery(self):
        self.handler.handle_api_listening_queue_upsert({
            'sourceType': 'youtube',
            'sourceId': 'abc12345678',
            'sourceTitle': 'Clip',
            'start': 1.0,
            'end': 4.5,
            'en': 'Gonna grab a coffee.',
        })
        item_id = self.responses[-1][1]['item']['id']

        # Assisted attempt should NOT increment independentHits
        self.handler.handle_api_listening_queue_attempt({
            'id': item_id, 'understood': True, 'assisted': True, 'speed': 1.0,
        })
        self.assertEqual(self.responses[-1][1]['item']['independentHits'], 0)
        self.assertEqual(self.responses[-1][1]['item']['status'], 'active')

        # Unassisted attempt at 0.75x should NOT increment independentHits
        self.handler.handle_api_listening_queue_attempt({
            'id': item_id, 'understood': True, 'assisted': False, 'speed': 0.75,
        })
        self.assertEqual(self.responses[-1][1]['item']['independentHits'], 0)

        # Two independent hits at 1.0x still keep status active (manual mastery only)
        for expected in (1, 2):
            self.handler.handle_api_listening_queue_attempt({
                'id': item_id, 'understood': True, 'assisted': False, 'speed': 1.0,
            })
            item = self.responses[-1][1]['item']
            self.assertEqual(item['independentHits'], expected)
            self.assertEqual(item['status'], 'active')

    def test_manual_mastery_reactivate_and_delete(self):
        self.handler.handle_api_listening_queue_upsert({
            'sourceType': 'local-audio',
            'sourceId': 'podcast.mp3',
            'sourceTitle': 'Episode 1',
            'start': 10.0,
            'end': 14.0,
            'en': 'Let me figure it out.',
        })
        item_id = self.responses[-1][1]['item']['id']

        self.handler.handle_api_listening_queue_status({'id': item_id, 'status': 'mastered'})
        code, res = self.responses[-1]
        self.assertEqual(code, 200)
        self.assertEqual(res['activeCount'], 0)
        self.assertEqual(res['masteredCount'], 1)
        self.assertEqual(res['item']['status'], 'mastered')

        self.handler.handle_api_listening_queue_status({'id': item_id, 'status': 'active'})
        self.assertEqual(self.responses[-1][1]['activeCount'], 1)

        self.handler.handle_api_listening_queue_status({'id': item_id, 'action': 'delete'})
        self.assertTrue(self.responses[-1][1]['deleted'])
        self.assertEqual(self.responses[-1][1]['activeCount'], 0)

    def test_http_roundtrip_listening_queue(self):
        server = backend.ThreadingHTTPServer(('127.0.0.1', 0), backend.RequestHandler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}'
            payload = json.dumps({
                'sourceType': 'youtube',
                'sourceId': 'dQw4w9WgXcQ',
                'sourceTitle': 'Demo',
                'start': 5.0,
                'end': 9.0,
                'en': 'Never gonna give you up.',
            }).encode('utf-8')
            req = urllib.request.Request(
                base + '/api/listening-queue/upsert',
                data=payload,
                headers={'Content-Type': 'application/json'},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                created = json.load(resp)
                self.assertTrue(created['success'])
                self.assertEqual(created['activeCount'], 1)

            with urllib.request.urlopen(base + '/api/listening-queue', timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                listed = json.load(resp)
                self.assertEqual(len(listed['items']), 1)
                self.assertEqual(listed['items'][0]['en'], 'Never gonna give you up.')
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
