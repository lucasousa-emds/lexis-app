import json
import os
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import vocab_review_server as srv


def test_safe_deck_slug_strips_traversal():
    assert srv.safe_deck_slug("../../etc/passwd") == "etcpasswd"
    assert srv.safe_deck_slug("..\\..\\evil") == "evil"
    assert srv.safe_deck_slug("ok-deck_1") == "ok-deck_1"
    assert srv.safe_deck_slug("////") == ""


def test_save_media_deck_confines_path(tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "MEDIA_DECKS_DIR", str(tmp_path / "decks"))
    deck = {"slug": "../../escape", "subdeck": "media:x", "entries": []}
    srv.save_media_deck(deck)
    assert deck["slug"] == "escape"
    assert (tmp_path / "decks" / "escape.json").exists()
    assert not (tmp_path / "escape.json").exists()
    srv.MEDIA_DECKS.pop("escape", None)
    srv.MWLD_BY_SUBDECK.pop("media:x", None)

    with pytest.raises(ValueError):
        srv.save_media_deck({"slug": "../", "subdeck": "media:y", "entries": []})


def test_translations_cache_only_saves_when_dirty(tmp_path, monkeypatch):
    target = tmp_path / "translations_cache.json"
    monkeypatch.setattr(srv, "TRANS_CACHE_FILE", str(target))
    monkeypatch.setattr(srv, "TRANSLATIONS_CACHE", srv._DirtyDict({"a": "b"}))
    srv.TRANSLATIONS_CACHE.dirty = False

    srv.save_translations_cache()
    assert not target.exists()

    srv.TRANSLATIONS_CACHE["c"] = "d"
    srv.save_translations_cache()
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": "b", "c": "d"}
    assert srv.TRANSLATIONS_CACHE.dirty is False

    mtime = target.stat().st_mtime_ns
    srv.save_translations_cache()
    assert target.stat().st_mtime_ns == mtime


def test_failed_flush_keeps_dirty_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "MAP_FILE", str(tmp_path / "missing_dir" / "map.json"))
    monkeypatch.setattr(srv, "KNOWLEDGE_MAP", {"mapa_vocabulario": {}})

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(srv.os, "replace", boom)
    os.makedirs(tmp_path / "missing_dir")
    srv.SAVE_DIRTY = True
    assert srv._flush_knowledge_map_once([]) is False
    assert srv.SAVE_DIRTY is True
    srv.SAVE_DIRTY = False


def test_corrupt_queue_is_quarantined_not_overwritten(tmp_path, monkeypatch):
    qfile = tmp_path / "listening_queue.json"
    qfile.write_text("{ not json", encoding="utf-8")
    monkeypatch.setattr(srv, "LISTENING_QUEUE_FILE", str(qfile))
    assert srv.load_listening_queue() == []
    preserved = [p for p in os.listdir(tmp_path) if ".corrupt-" in p]
    assert len(preserved) == 1


def test_queue_reads_utf8_bom(tmp_path, monkeypatch):
    qfile = tmp_path / "listening_queue.json"
    qfile.write_bytes(b"\xef\xbb\xbf" + json.dumps({"items": [{"id": "1"}]}).encode("utf-8"))
    monkeypatch.setattr(srv, "LISTENING_QUEUE_FILE", str(qfile))
    assert srv.load_listening_queue() == [{"id": "1"}]


@pytest.fixture()
def live_server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.RequestHandler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def _post(url, body: bytes, headers=None):
    req = urllib.request.Request(url, data=body, method="POST", headers=headers or {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def test_post_invalid_json_returns_400(live_server):
    assert _post(live_server + "/api/mark-remaining-known", b"{ broken") == 400


def test_post_non_object_returns_400(live_server):
    assert _post(live_server + "/api/mark-remaining-known", b"[1,2,3]") == 400


def test_post_oversized_returns_413(live_server, monkeypatch):
    monkeypatch.setattr(srv, "MAX_JSON_BODY_BYTES", 10)
    assert _post(live_server + "/api/mark-remaining-known", b"{" + b" " * 64 + b"}") == 413
