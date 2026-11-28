"""Tests for enriched /api/analytics telemetry (84d heatmap, streaks, funnel, ROI, Listening)."""
import datetime
import importlib.util
import os
import pathlib
import tempfile
import unittest

SOURCE = pathlib.Path(os.environ.get(
    'LEXIS_BACKEND_PATH',
    str(pathlib.Path(__file__).resolve().parents[1] / 'vocab_review_server.py'),
))
spec = importlib.util.spec_from_file_location('lexis_analytics_under_test', SOURCE)
backend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backend)


class EnrichedAnalyticsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_lq = backend.LISTENING_QUEUE_FILE
        self._orig_lv = backend.LIBRARY_VIDEOS_FILE
        backend.LISTENING_QUEUE_FILE = os.path.join(self._tmp.name, 'lq.json')
        backend.LIBRARY_VIDEOS_FILE = os.path.join(self._tmp.name, 'lv.json')

        today = datetime.datetime.now(datetime.timezone.utc).date()
        yesterday = today - datetime.timedelta(days=1)

        backend.MWLD_BY_SUBDECK = {
            '01k': [{'word': 'apple', 'pos': 'noun'}, {'word': 'run', 'pos': 'verb'}],
            '11k': [{'word': 'ephemeral', 'pos': 'adjective'}],
            'pv-top150': [{'word': 'give up', 'pos': 'phrasal verb'}],
        }
        backend.KNOWLEDGE_MAP = {
            'mapa_vocabulario': {
                'apple': {
                    'status_geral': 'conhecido',
                    'acepcoes': [{
                        'status': 'conhecido',
                        'pos': 'noun',
                        'confirmado_em': today.isoformat() + 'T10:00:00Z',
                    }],
                },
                'ephemeral': {
                    'status_geral': 'desconhecido',
                    'acepcoes': [{
                        'status': 'desconhecido',
                        'pos': 'adjective',
                        'definicao': 'lasting for a very short time',
                        'frase_exemplo': 'Fame is ephemeral in modern media.',
                        'confirmado_em': yesterday.isoformat() + 'T10:00:00Z',
                    }],
                },
            },
            'estatisticas': {},
        }
        backend.upsert_listening_queue_item({
            'sourceType': 'youtube',
            'sourceId': 'UF8uR6Z6KLc',
            'sourceTitle': 'Stanford',
            'start': 1.0,
            'end': 4.0,
            'en': 'Stay hungry, stay foolish.',
        })
        self.responses = []
        self.handler = object.__new__(backend.RequestHandler)
        self.handler.send_json = lambda data, code=200: self.responses.append((code, data))

    def tearDown(self):
        backend.LISTENING_QUEUE_FILE = self._orig_lq
        backend.LIBRARY_VIDEOS_FILE = self._orig_lv
        self._tmp.cleanup()

    def test_analytics_returns_heatmap_streaks_funnel_listening_and_roi(self):
        self.handler.handle_api_analytics()
        code, res = self.responses[-1]
        self.assertEqual(code, 200)
        self.assertTrue(res['success'])

        # 84-day heatmap & streak calculation
        self.assertEqual(len(res['heatmap_84d']), 84)
        act = res['activity_summary']
        self.assertEqual(act['current_streak'], 2)
        self.assertGreaterEqual(act['longest_streak'], 2)
        self.assertEqual(act['last_7d_total'], 2)

        # Zipf comprehension & advanced bands
        self.assertGreater(res['totals']['estimated_text_comprehension_pct'], 0.0)
        self.assertEqual(len(res['cefr_bands_advanced']), 1)
        self.assertEqual(res['cefr_bands_advanced'][0]['subdeck'], '11k')

        # Funnel & Listening stats & ROI priority decks
        self.assertEqual(res['pipeline_funnel']['evaluated'], 2)
        self.assertEqual(res['pipeline_funnel']['captured_gaps'], 1)
        self.assertEqual(res['listening_stats']['active_clips'], 1)
        self.assertGreaterEqual(len(res['priority_decks']), 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
