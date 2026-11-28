"""Tests for saved local audios, HTTP Range streaming, SRT persistence, full backup, and Anki listening decouple."""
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
spec = importlib.util.spec_from_file_location('lexis_audit_fixes_under_test', SOURCE)
backend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backend)


class MissingPiecesAuditTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_lq = backend.LISTENING_QUEUE_FILE
        self._orig_lv = backend.LIBRARY_VIDEOS_FILE
        self._orig_la = backend.LIBRARY_AUDIOS_FILE
        self._orig_lm = backend.LIBRARY_MEDIA_DIR
        self._orig_md = backend.MEDIA_DECKS_DIR
        backend.LISTENING_QUEUE_FILE = os.path.join(self._tmp.name, 'lq.json')
        backend.LIBRARY_VIDEOS_FILE = os.path.join(self._tmp.name, 'lv.json')
        backend.LIBRARY_AUDIOS_FILE = os.path.join(self._tmp.name, 'la.json')
        backend.LIBRARY_MEDIA_DIR = os.path.join(self._tmp.name, 'library_media')
        backend.MEDIA_DECKS_DIR = os.path.join(self._tmp.name, 'media_decks')
        backend.KNOWLEDGE_MAP = {'mapa_vocabulario': {}, 'estatisticas': {}}
        backend.save_knowledge_map_memory = lambda: None

    def tearDown(self):
        backend.LISTENING_QUEUE_FILE = self._orig_lq
        backend.LIBRARY_VIDEOS_FILE = self._orig_lv
        backend.LIBRARY_AUDIOS_FILE = self._orig_la
        backend.LIBRARY_MEDIA_DIR = self._orig_lm
        backend.MEDIA_DECKS_DIR = self._orig_md
        self._tmp.cleanup()

    def test_upload_audio_range_stream_segments_and_delete(self):
        server = backend.ThreadingHTTPServer(('127.0.0.1', 0), backend.RequestHandler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}'
            fake_mp3 = b'ID3' + (b'\x00\x01\x02\x03' * 64)
            up_req = urllib.request.Request(
                base + '/api/library/media/upload',
                data=fake_mp3,
                headers={
                    'Content-Type': 'application/octet-stream',
                    'X-Filename': 'episode_01.mp3',
                    'X-Title': 'Episode 01',
                    'X-Kind': 'audio',
                },
                method='POST',
            )
            with urllib.request.urlopen(up_req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                up_data = json.load(resp)
                self.assertTrue(up_data['success'])
                item = up_data['item']
                self.assertEqual(item['title'], 'Episode 01')

            # HTTP 206 Range request for seeking
            range_req = urllib.request.Request(
                base + item['url'],
                headers={'Range': 'bytes=0-9'},
            )
            with urllib.request.urlopen(range_req, timeout=5) as resp:
                self.assertEqual(resp.status, 206)
                chunk = resp.read()
                self.assertEqual(len(chunk), 10)
                self.assertEqual(chunk, fake_mp3[:10])

            # Attach SRT segments permanently
            seg_req = urllib.request.Request(
                base + '/api/library/audios/segments',
                data=json.dumps({
                    'id': item['id'],
                    'segments': [{'start': 1.0, 'end': 3.5, 'en': 'Hello there.', 'pt': 'Ola.'}],
                }).encode('utf-8'),
                headers={'Content-Type': 'application/json'},
            )
            with urllib.request.urlopen(seg_req, timeout=5) as resp:
                seg_data = json.load(resp)
                self.assertTrue(seg_data['success'])
                self.assertEqual(len(seg_data['item']['segments']), 1)

            # Delete file & metadata
            del_req = urllib.request.Request(
                base + '/api/library/audios/delete',
                data=json.dumps({'id': item['id']}).encode('utf-8'),
                headers={'Content-Type': 'application/json'},
            )
            with urllib.request.urlopen(del_req, timeout=5) as resp:
                del_data = json.load(resp)
                self.assertTrue(del_data['removed'])
                self.assertEqual(len(del_data['items']), 0)
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=2)

    def test_youtube_segments_persist_and_backup_roundtrip(self):
        # Mock oEmbed so test never hits external network
        backend.fetch_youtube_oembed_title = lambda vid: f'Fetched Title {vid}'
        item, err = backend.upsert_library_video({
            'url': 'https://youtu.be/UF8uR6Z6KLc',
            'segments': [{'start': 2.0, 'end': 5.0, 'en': 'Custom SRT line'}],
        })
        self.assertIsNone(err)
        self.assertEqual(item['title'], 'Fetched Title UF8uR6Z6KLc')
        self.assertEqual(len(item['segments']), 1)

        backend.upsert_listening_queue_item({
            'sourceType': 'youtube',
            'sourceId': 'UF8uR6Z6KLc',
            'sourceTitle': 'Stanford',
            'start': 2.0,
            'end': 5.0,
            'en': 'Custom SRT line',
        })

        server = backend.ThreadingHTTPServer(('127.0.0.1', 0), backend.RequestHandler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}'
            with urllib.request.urlopen(base + '/api/backup/export', timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                bundle = json.load(resp)
                self.assertEqual(len(bundle['listening_queue']), 1)
                self.assertEqual(len(bundle['library_videos']), 1)

            # Wipe files and restore via /api/backup/import
            os.remove(backend.LISTENING_QUEUE_FILE)
            os.remove(backend.LIBRARY_VIDEOS_FILE)
            imp_req = urllib.request.Request(
                base + '/api/backup/import',
                data=json.dumps(bundle).encode('utf-8'),
                headers={'Content-Type': 'application/json'},
            )
            with urllib.request.urlopen(imp_req, timeout=5) as resp:
                self.assertTrue(json.load(resp)['success'])
            self.assertEqual(len(backend.load_listening_queue()), 1)
            self.assertEqual(len(backend.load_library_videos()), 1)
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=2)

    def test_listening_inject_anki_does_not_touch_vocabulary_map(self):
        handler = object.__new__(backend.RequestHandler)
        responses = []
        handler.send_json = lambda data, code=200: responses.append((code, data))
        backend.invoke_anki = lambda action, **kw: (_ for _ in ()).throw(RuntimeError('offline'))
        handler.handle_api_listening_inject_anki({'en': 'Test clip', 'sourceTitle': 'Demo'})
        self.assertEqual(backend.KNOWLEDGE_MAP['mapa_vocabulario'], {})


if __name__ == '__main__':
    unittest.main(verbosity=2)
