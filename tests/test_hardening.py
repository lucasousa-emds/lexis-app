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


def _request_raw(url, method="GET", body=None, headers=None):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def test_sync_blocks_external_ssrf_url(live_server):
    payload = json.dumps({"cloud_url": "https://evil.example.com"}).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    assert _post(live_server + "/api/sync", payload, headers) == 400
    assert _post(live_server + "/api/sync-cloud", payload, headers) == 400


def test_api_token_enforced_when_configured(live_server, monkeypatch):
    monkeypatch.setenv("LEXIS_API_TOKEN", "secret-123")
    code, _, _ = _request_raw(live_server + "/api/backup/export")
    assert code == 401
    code, _, _ = _request_raw(
        live_server + "/api/backup/export",
        headers={"Authorization": "Bearer secret-123"},
    )
    assert code == 200
    code, _, _ = _request_raw(
        live_server + "/api/backup/export",
        headers={"X-Lexis-Token": "secret-123"},
    )
    assert code == 200


def test_media_upload_rejects_bad_ext_and_oversized(live_server, tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "LIBRARY_MEDIA_DIR", str(tmp_path / "library_media"))
    monkeypatch.setattr(srv, "LIBRARY_AUDIOS_FILE", str(tmp_path / "library_audios.json"))
    code_ext, _, _ = _request_raw(
        live_server + "/api/library/media/upload",
        method="POST",
        body=b"MZ\x90\x00",
        headers={"Content-Type": "application/octet-stream", "X-Filename": "payload.exe"},
    )
    assert code_ext == 400

    monkeypatch.setattr(srv, "MAX_MEDIA_UPLOAD_BYTES", 10)
    code_big, _, _ = _request_raw(
        live_server + "/api/library/media/upload",
        method="POST",
        body=b"01234567890123456789",
        headers={"Content-Type": "application/octet-stream", "X-Filename": "clip.mp3"},
    )
    assert code_big == 413


def test_media_streaming_range_suffix_416_and_head(live_server, tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "LIBRARY_MEDIA_DIR", str(tmp_path / "library_media"))
    monkeypatch.setattr(srv, "LIBRARY_AUDIOS_FILE", str(tmp_path / "library_audios.json"))
    payload = b"0123456789abcdefghij"
    up_code, _, up_body = _request_raw(
        live_server + "/api/library/media/upload",
        method="POST",
        body=payload,
        headers={"Content-Type": "application/octet-stream", "X-Filename": "sample.mp3"},
    )
    assert up_code == 200
    media_url = json.loads(up_body.decode("utf-8"))["item"]["url"]

    c1, h1, b1 = _request_raw(live_server + media_url, headers={"Range": "bytes=0-4"})
    assert c1 == 206
    assert b1 == b"01234"
    assert h1.get("Content-Range") == "bytes 0-4/20"

    c2, h2, b2 = _request_raw(live_server + media_url, headers={"Range": "bytes=-5"})
    assert c2 == 206
    assert b2 == b"fghij"
    assert h2.get("Content-Range") == "bytes 15-19/20"

    c3, h3, _ = _request_raw(live_server + media_url, headers={"Range": "bytes=99-120"})
    assert c3 == 416
    assert h3.get("Content-Range") == "bytes */20"

    ch_ok, hh_ok, bh_ok = _request_raw(live_server + media_url, method="HEAD")
    assert ch_ok == 200
    assert hh_ok.get("Accept-Ranges") == "bytes"
    assert hh_ok.get("Content-Length") == "20"
    assert bh_ok == b""

    ch_miss, _, _ = _request_raw(live_server + "/library-media/does_not_exist.mp3", method="HEAD")
    assert ch_miss == 404


def test_backup_import_is_idempotent_and_restores_audios_meta(live_server, tmp_path, monkeypatch):
    lq_file = tmp_path / "listening_queue.json"
    lv_file = tmp_path / "library_videos.json"
    la_file = tmp_path / "library_audios.json"
    decks_dir = tmp_path / "media_decks"
    monkeypatch.setattr(srv, "LISTENING_QUEUE_FILE", str(lq_file))
    monkeypatch.setattr(srv, "LIBRARY_VIDEOS_FILE", str(lv_file))
    monkeypatch.setattr(srv, "LIBRARY_AUDIOS_FILE", str(la_file))
    monkeypatch.setattr(srv, "MEDIA_DECKS_DIR", str(decks_dir))
    monkeypatch.setattr(srv, "KNOWLEDGE_MAP", {"mapa_vocabulario": {}, "estatisticas": {}})
    monkeypatch.setattr(srv, "save_knowledge_map_memory", lambda: None)

    srv.save_listening_queue([{
        "id": "lq_1",
        "en": "Hello world",
        "attempts": 3,
        "independentHits": 2,
        "status": "mastered",
    }])
    srv.save_library_videos([{
        "id": "yt_abc",
        "videoId": "abc12345678",
        "title": "Demo Video",
    }])
    srv.save_library_audios([{
        "id": "lib_audio_1",
        "filename": "lib_audio_1.mp3",
        "title": "Demo Audio",
    }])

    exp_code, _, exp_body = _request_raw(live_server + "/api/backup/export")
    assert exp_code == 200
    bundle_bytes = exp_body

    lq_file.unlink()
    lv_file.unlink()
    la_file.unlink()

    headers = {"Content-Type": "application/json"}
    assert _post(live_server + "/api/backup/import", bundle_bytes, headers) == 200
    assert _post(live_server + "/api/backup/import", bundle_bytes, headers) == 200

    restored_lq = srv.load_listening_queue()
    assert len(restored_lq) == 1
    assert restored_lq[0]["attempts"] == 3
    assert restored_lq[0]["status"] == "mastered"
    assert len(srv.load_library_videos()) == 1
    restored_la = srv.load_library_audios()
    assert len(restored_la) == 1
    assert restored_la[0]["id"] == "lib_audio_1"

    assert _post(live_server + "/api/backup/import", b'{"listening_queue": "bad"}', headers) == 400
