"""Tests for persistent YouTube video library endpoints (/api/library/videos*)."""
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
spec = importlib.util.spec_from_file_location('lexis_library_videos_under_test', SOURCE)
backend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backend)


class LibraryVideosTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_file = backend.LIBRARY_VIDEOS_FILE
        backend.LIBRARY_VIDEOS_FILE = os.path.join(self._tmp.name, 'library_videos.json')
        self.responses = []
        self.handler = object.__new__(backend.RequestHandler)
        self.handler.send_json = lambda data, code=200: self.responses.append((code, data))

    def tearDown(self):
        backend.LIBRARY_VIDEOS_FILE = self._orig_file
        self._tmp.cleanup()

    def test_save_parses_watch_and_short_urls_and_updates_idempotently(self):
        self.handler.handle_api_library_videos_save({
            'url': 'https://www.youtube.com/watch?v=UF8uR6Z6KLc',
            'title': 'Steve Jobs Stanford',
        })
        code, res = self.responses[-1]
        self.assertEqual(code, 200)
        self.assertTrue(res['success'])
        self.assertEqual(res['item']['videoId'], 'UF8uR6Z6KLc')
        self.assertEqual(len(res['items']), 1)

        # Updating same video via youtu.be short URL should not duplicate
        self.handler.handle_api_library_videos_save({
            'url': 'https://youtu.be/UF8uR6Z6KLc?t=30',
            'title': 'Stanford Speech 2005',
        })
        code, res = self.responses[-1]
        self.assertEqual(code, 200)
        self.assertEqual(len(res['items']), 1)
        self.assertEqual(res['item']['title'], 'Stanford Speech 2005')

    def test_invalid_url_rejected(self):
        self.handler.handle_api_library_videos_save({'url': 'https://example.com/not-youtube'})
        code, res = self.responses[-1]
        self.assertEqual(code, 400)
        self.assertFalse(res['success'])

    def test_delete_and_http_roundtrip(self):
        server = backend.ThreadingHTTPServer(('127.0.0.1', 0), backend.RequestHandler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}'
            save_req = urllib.request.Request(
                base + '/api/library/videos/save',
                data=json.dumps({'url': 'https://www.youtube.com/watch?v=dQw4w9WgXcQ', 'title': 'Demo Video'}).encode(),
                headers={'Content-Type': 'application/json'},
            )
            with urllib.request.urlopen(save_req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(len(json.load(resp)['items']), 1)

            with urllib.request.urlopen(base + '/api/library/videos', timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(json.load(resp)['items'][0]['title'], 'Demo Video')

            del_req = urllib.request.Request(
                base + '/api/library/videos/delete',
                data=json.dumps({'videoId': 'dQw4w9WgXcQ'}).encode(),
                headers={'Content-Type': 'application/json'},
            )
            with urllib.request.urlopen(del_req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                data = json.load(resp)
                self.assertTrue(data['removed'])
                self.assertEqual(len(data['items']), 0)
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
