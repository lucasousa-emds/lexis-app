"""Tests for Spoiler-Free Chapter Tracking and i+1 Media Sentence Index."""
import importlib.util
import json
import os
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('lexis_spoiler_under_test', ROOT / 'vocab_review_server.py')
backend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backend)
media_miner = backend.media_miner


class SpoilerShieldTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_md_dir = backend.MEDIA_DECKS_DIR
        self._orig_md = dict(backend.MEDIA_DECKS)
        backend.MEDIA_DECKS_DIR = self._tmp.name
        backend.MEDIA_DECKS = {}
        backend.KNOWLEDGE_MAP = {
            'mapa_vocabulario': {
                'hero': {'status_geral': 'conhecido', 'acepcoes': [{'status': 'conhecido'}]},
                'walked': {'status_geral': 'conhecido', 'acepcoes': [{'status': 'conhecido'}]},
                'slowly': {'status_geral': 'conhecido', 'acepcoes': [{'status': 'conhecido'}]},
                'through': {'status_geral': 'conhecido', 'acepcoes': [{'status': 'conhecido'}]},
                'dark': {'status_geral': 'conhecido', 'acepcoes': [{'status': 'conhecido'}]},
                'forest': {'status_geral': 'conhecido', 'acepcoes': [{'status': 'conhecido'}]},
                'king': {'status_geral': 'conhecido', 'acepcoes': [{'status': 'conhecido'}]},
                'died': {'status_geral': 'conhecido', 'acepcoes': [{'status': 'conhecido'}]},
                'final': {'status_geral': 'conhecido', 'acepcoes': [{'status': 'conhecido'}]},
                'battle': {'status_geral': 'conhecido', 'acepcoes': [{'status': 'conhecido'}]},
            },
            'estatisticas': {},
        }
        backend.save_knowledge_map_memory = lambda: None
        self.chapters = [
            {'index': 1, 'title': 'Chapter 1: Beginning', 'text': 'The hero walked slowly through the dark forest and heard a faint sound.'},
            {'index': 2, 'title': 'Chapter 2: Climax', 'text': 'The king died in the final battle after a brutal betrayal of his guard.'},
            {'index': 3, 'title': 'Chapter 3: Epilogue', 'text': 'The hero walked slowly through the dark forest with a faint smile.'},
        ]
        self.slug = 'epic-novel'
        self.db_path = os.path.join(self._tmp.name, f'{self.slug}.db')
        media_miner.build_chapter_sentence_index(self.db_path, self.chapters, backend.MWLD_BY_WORD)
        backend.MEDIA_DECKS[self.slug] = {
            'slug': self.slug,
            'subdeck': f'media:{self.slug}',
            'title': 'Epic Novel',
            'chapter_label': 'Obra Completa (3 cap.)',
            'media_type': 'book',
            'total_chapters': 3,
            'current_chapter': 1,
            'has_sentence_index': True,
            'entries': [],
        }
        self.responses = []
        self.handler = object.__new__(backend.RequestHandler)
        self.handler.send_json = lambda data, code=200: self.responses.append((code, data))

    def tearDown(self):
        backend.MEDIA_DECKS_DIR = self._orig_md_dir
        backend.MEDIA_DECKS = self._orig_md
        self._tmp.cleanup()

    def test_never_leaks_future_chapter_spoilers(self):
        # User is on Chapter 1: "betrayal" ONLY appears in Chapter 2 & 3 -> MUST NOT leak Chapter 2/3!
        self.handler.handle_api_media_capture_word({
            'slug': self.slug,
            'word': 'betrayal',
            'current_chapter': 1,
            'save_to_vocab': True,
        })
        code, res = self.responses[-1]
        self.assertEqual(code, 200)
        self.assertTrue(res['success'])
        self.assertEqual(res['source'], 'neutral_fallback')
        self.assertIsNone(res['chapter_idx'])
        self.assertNotIn('king died', res['sentence'].lower())

    def test_returns_most_recent_passed_chapter_when_unlocked(self):
        # Advance user to Chapter 2 -> now "betrayal" from Chapter 2 is allowed, still NOT Chapter 3
        self.handler.handle_api_media_progress({'slug': self.slug, 'current_chapter': 2})
        self.assertEqual(self.responses[-1][1]['current_chapter'], 2)

        self.handler.handle_api_media_capture_word({
            'slug': self.slug,
            'word': 'betrayal',
            'save_to_vocab': True,
        })
        code, res = self.responses[-1]
        self.assertEqual(code, 200)
        self.assertEqual(res['source'], 'media')
        self.assertEqual(res['chapter_idx'], 2)
        self.assertIn('betrayal', res['sentence'].lower())
        # Saved as Gap in knowledge map
        self.assertIn('betrayal', backend.KNOWLEDGE_MAP['mapa_vocabulario'])
        self.assertEqual(backend.KNOWLEDGE_MAP['mapa_vocabulario']['betrayal']['status_geral'], 'desconhecido')

    def test_prefers_most_recent_chapter_up_to_limit(self):
        # "faint" appears in Chapter 1 and Chapter 3; at Chapter 3 it should prefer Chapter 3
        self.handler.handle_api_media_capture_word({
            'slug': self.slug,
            'word': 'faint',
            'current_chapter': 3,
            'save_to_vocab': False,
        })
        code, res = self.responses[-1]
        self.assertEqual(code, 200)
        self.assertEqual(res['source'], 'media')
        self.assertEqual(res['chapter_idx'], 3)


if __name__ == '__main__':
    unittest.main(verbosity=2)
