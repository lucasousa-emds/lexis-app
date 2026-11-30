#!/usr/bin/env python3
"""
vocab_review_server.py (Edição de Alta Performance / Zero Gargalo)
Servidor Local de Triagem Ultrarrápida de Vocabulário MWLD & Integração Anki.
- ThreadingHTTPServer multi-thread para requisições paralelas sem fila
- Tradução 100% assíncrona em fila de background (sem travar carregamento de página)
- Gravação de disco em background com persistência atômica
- Latência média por requisição: < 5ms
"""

import os
import re
import sys
import json
import time
import queue
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timezone, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import threading
import atexit
import sqlite3
import socket
_SRV_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRV_DIR not in sys.path:
    sys.path.insert(0, _SRV_DIR)
import media_miner
import lexical_counting as lc

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

PORT = int(os.environ.get("PORT", 5050))
WORKSPACE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(WORKSPACE_DIR, "static")
PERSISTENT_DATA_DIR = os.environ.get("LEXIS_DATA_DIR", "").strip()
SEED_MAP_FILE = os.path.join(WORKSPACE_DIR, "knowledge_map_english.json")
MAP_FILE = os.path.join(PERSISTENT_DATA_DIR, "knowledge_map_english.json") if PERSISTENT_DATA_DIR else SEED_MAP_FILE
LISTENING_QUEUE_FILE = os.path.join(PERSISTENT_DATA_DIR, "listening_queue.json") if PERSISTENT_DATA_DIR else os.path.join(WORKSPACE_DIR, "listening_queue.json")
LISTENING_QUEUE_LOCK = threading.RLock()
MAX_JSON_BODY_BYTES = 64 * 1024 * 1024
LIBRARY_VIDEOS_FILE = os.path.join(PERSISTENT_DATA_DIR, "library_videos.json") if PERSISTENT_DATA_DIR else os.path.join(WORKSPACE_DIR, "library_videos.json")
LIBRARY_VIDEOS_LOCK = threading.RLock()
LIBRARY_AUDIOS_FILE = os.path.join(PERSISTENT_DATA_DIR, "library_audios.json") if PERSISTENT_DATA_DIR else os.path.join(WORKSPACE_DIR, "library_audios.json")
LIBRARY_AUDIOS_LOCK = threading.RLock()
LIBRARY_MEDIA_DIR = os.path.join(PERSISTENT_DATA_DIR, "library_media") if PERSISTENT_DATA_DIR else os.path.join(WORKSPACE_DIR, "library_media")
MEDIA_DECKS_DIR = os.path.join(PERSISTENT_DATA_DIR, "media_decks") if PERSISTENT_DATA_DIR else os.path.join(WORKSPACE_DIR, "media_decks")
MWLD_FILE = os.path.join(WORKSPACE_DIR, "mwld_source", "notes.csv")
TRANS_CACHE_FILE = os.path.join(WORKSPACE_DIR, "mwld_source", "translations_cache.json")
JEV_CACHE_FILE = os.path.join(WORKSPACE_DIR, "mwld_source", "jev_cache.json")
STRUCTURES_FILE = os.path.join(WORKSPACE_DIR, "mwld_source", "structures_entries.json")
ANKI_URL = "http://127.0.0.1:8765"
TYPESAFE_URL = "https://api.typesafe.ai/v1/systemone"

# Integração Mairo Vergara (Anki SQLite & Mídia)
def _resolve_anki_paths():
    env_db = os.environ.get("ANKI_DB_PATH")
    env_media = os.environ.get("ANKI_MEDIA_DIR")
    if env_db and env_media:
        return env_db, env_media
    candidates = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(os.path.join(appdata, "Anki2", "Usuário 1"))
    candidates.append(os.path.expanduser("~/.var/app/net.ankiweb.Anki/data/Anki2/Usuário 1"))
    candidates.append(os.path.expanduser("~/.local/share/Anki2/Usuário 1"))
    candidates.append(os.path.expanduser("~/Library/Application Support/Anki2/Usuário 1"))
    for base in candidates:
        db = os.path.join(base, "collection.anki2")
        media = os.path.join(base, "collection.media")
        if os.path.exists(db):
            return db, media
    default_base = os.path.expanduser("~/.var/app/net.ankiweb.Anki/data/Anki2/Usuário 1")
    return (env_db or os.path.join(default_base, "collection.anki2")), (env_media or os.path.join(default_base, "collection.media"))

ANKI_DB_PATH, ANKI_MEDIA_DIR = _resolve_anki_paths()
MAIRO_SENTENCES_BY_KEYWORD = {}
MAIRO_SENTENCES_BY_WORD = {}

# Cache em memória
KNOWLEDGE_MAP = {}
MWLD_ENTRIES = []
MWLD_BY_SUBDECK = {}
MWLD_BY_WORD = {}
STRUCTURES_BY_SUBDECK = {}
MEDIA_DECKS = {}


class _DirtyDict(dict):
    """dict que marca alteracao real para evitar regravar JSON grande sem necessidade."""
    dirty = False

    def __setitem__(self, key, value):
        if key not in self or dict.__getitem__(self, key) != value:
            self.dirty = True
        dict.__setitem__(self, key, value)


TRANSLATIONS_CACHE = _DirtyDict()
JEV_CACHE = {}
LOCK = threading.RLock()
SAVE_DIRTY = False
DEFAULT_CLOUD_URL = os.environ.get("LEXIS_CLOUD_URL", "https://lexis-app-704932267423.us-central1.run.app")

# Fila para traduções em background (sem travar a requisição do usuário)
TRANSLATE_QUEUE = queue.Queue()


def _now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


_ATOMIC_SEQ = [0]
_ATOMIC_SEQ_LOCK = threading.Lock()


def _atomic_write_json(path, payload, indent=None):
    """Escrita atomica com tmp unico por escrita (evita corrida entre threads) e fsync."""
    with _ATOMIC_SEQ_LOCK:
        _ATOMIC_SEQ[0] += 1
        seq = _ATOMIC_SEQ[0]
    tmp = f"{path}.{os.getpid()}.{seq}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=indent)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _quarantine_corrupt_file(path):
    """Preserva arquivo ilegivel como .corrupt-<ts> para que nenhum upsert posterior o sobrescreva."""
    try:
        if os.path.exists(path):
            dest = f"{path}.corrupt-{int(time.time())}"
            os.replace(path, dest)
            print(f"Arquivo ilegivel preservado em {dest}")
    except Exception as e:
        print(f"Falha ao preservar arquivo corrompido {path}: {e}")


def safe_deck_slug(value):
    """Slug de deck restrito a [a-zA-Z0-9_-]; vazio se invalido."""
    return re.sub(r"[^a-zA-Z0-9_-]", "", str(value or ""))[:120]


def load_listening_queue():
    with LISTENING_QUEUE_LOCK:
        if not os.path.exists(LISTENING_QUEUE_FILE):
            return []
        try:
            with open(LISTENING_QUEUE_FILE, "r", encoding="utf-8-sig") as f:
                raw = json.load(f)
            if isinstance(raw, dict) and isinstance(raw.get("items"), list):
                return raw["items"]
            if isinstance(raw, list):
                return raw
            return []
        except Exception:
            _quarantine_corrupt_file(LISTENING_QUEUE_FILE)
            return []


def save_listening_queue(items):
    with LISTENING_QUEUE_LOCK:
        parent = os.path.dirname(os.path.abspath(LISTENING_QUEUE_FILE))
        if parent:
            os.makedirs(parent, exist_ok=True)
        payload = {"version": 1, "updatedAt": _now_iso(), "items": items}
        _atomic_write_json(LISTENING_QUEUE_FILE, payload, indent=2)


def _normalize_float(val, default=0.0):
    try:
        n = float(val)
        return round(max(0.0, n), 3)
    except Exception:
        return default


def upsert_listening_queue_item(data):
    en = (data.get("en") or "").strip()
    source_id = (data.get("sourceId") or "").strip()
    source_type = (data.get("sourceType") or "youtube").strip()
    if source_type not in ("youtube", "local-video", "local-audio"):
        source_type = "youtube"
    start = _normalize_float(data.get("start"), 0.0)
    end = _normalize_float(data.get("end"), start)
    if not en and end <= start:
        return None, "Trecho invalido: informe texto ou intervalo de tempo."
    if not source_id:
        source_id = (data.get("sourceTitle") or "unknown").strip()
    item_id = (data.get("id") or "").strip()
    if not item_id:
        import hashlib
        raw_key = f"{source_type}|{source_id}|{start:.3f}|{end:.3f}|{en.lower()}"
        item_id = "lq_" + hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:12]
    now = _now_iso()
    with LISTENING_QUEUE_LOCK:
        items = load_listening_queue()
        existing = next((it for it in items if it.get("id") == item_id), None)
        if existing is not None:
            existing["sourceType"] = source_type
            existing["sourceId"] = source_id
            existing["sourceTitle"] = (data.get("sourceTitle") or existing.get("sourceTitle") or source_id).strip()
            existing["start"] = start
            existing["end"] = end
            if en:
                existing["en"] = en
            pt = (data.get("pt") or "").strip()
            if pt:
                existing["pt"] = pt
            existing["status"] = "active"
            existing["attempts"] = int(existing.get("attempts", 0)) + 1
            existing["lastAssisted"] = bool(data.get("assisted", False))
            existing["updatedAt"] = now
            target = existing
        else:
            target = {
                "id": item_id,
                "sourceType": source_type,
                "sourceId": source_id,
                "sourceTitle": (data.get("sourceTitle") or source_id).strip(),
                "start": start,
                "end": end,
                "en": en,
                "pt": (data.get("pt") or "").strip(),
                "status": "active",
                "attempts": 1,
                "independentHits": 0,
                "lastAssisted": bool(data.get("assisted", False)),
                "createdAt": now,
                "updatedAt": now,
            }
            items.insert(0, target)
        save_listening_queue(items)
        return target, None


def record_listening_queue_attempt(data):
    item_id = (data.get("id") or "").strip()
    if not item_id:
        return None, "id obrigatorio"
    understood = bool(data.get("understood", False))
    assisted = bool(data.get("assisted", False))
    speed = _normalize_float(data.get("speed"), 1.0)
    now = _now_iso()
    with LISTENING_QUEUE_LOCK:
        items = load_listening_queue()
        existing = next((it for it in items if it.get("id") == item_id), None)
        if existing is None:
            return None, "item_not_found"
        existing["attempts"] = int(existing.get("attempts", 0)) + 1
        existing["lastAssisted"] = assisted
        if understood and (not assisted) and speed >= 1.0:
            existing["independentHits"] = int(existing.get("independentHits", 0)) + 1
        # Mastery is strictly manual (never auto-mastered here).
        existing["updatedAt"] = now
        save_listening_queue(items)
        return existing, None


def update_listening_queue_status(data):
    item_id = (data.get("id") or "").strip()
    if not item_id:
        return None, "id obrigatorio"
    action = (data.get("action") or "").strip()
    status = (data.get("status") or "").strip()
    now = _now_iso()
    with LISTENING_QUEUE_LOCK:
        items = load_listening_queue()
        idx = next((i for i, it in enumerate(items) if it.get("id") == item_id), None)
        if idx is None:
            return None, "item_not_found"
        if action == "delete":
            removed = items.pop(idx)
            save_listening_queue(items)
            return {"deleted": True, "id": removed.get("id")}, None
        if status not in ("active", "mastered"):
            return None, "status invalido (use 'active' ou 'mastered')"
        items[idx]["status"] = status
        items[idx]["updatedAt"] = now
        save_listening_queue(items)
        return {"item": items[idx]}, None


def extract_youtube_video_id(raw_value):
    val = (raw_value or "").strip()
    if re.fullmatch(r"[\w-]{11}", val):
        return val
    try:
        parsed = urllib.parse.urlparse(val)
        host = (parsed.hostname or "").lower()
        if host in ("youtu.be", "www.youtu.be"):
            cand = parsed.path.lstrip("/").split("/")[0]
            if re.fullmatch(r"[\w-]{11}", cand):
                return cand
        if host in ("youtube.com", "www.youtube.com", "m.youtube.com", "www.youtube-nocookie.com"):
            qs = urllib.parse.parse_qs(parsed.query)
            if "v" in qs and re.fullmatch(r"[\w-]{11}", qs["v"][0]):
                return qs["v"][0]
            m = re.match(r"^/(?:embed|shorts|live)/([\w-]{11})", parsed.path)
            if m:
                return m.group(1)
    except Exception:
        pass
    return ""


def load_library_videos():
    with LIBRARY_VIDEOS_LOCK:
        if not os.path.exists(LIBRARY_VIDEOS_FILE):
            return []
        try:
            with open(LIBRARY_VIDEOS_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict) and isinstance(raw.get("items"), list):
                return raw["items"]
            if isinstance(raw, list):
                return raw
            return []
        except Exception:
            return []


def save_library_videos(items):
    with LIBRARY_VIDEOS_LOCK:
        parent = os.path.dirname(os.path.abspath(LIBRARY_VIDEOS_FILE))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = LIBRARY_VIDEOS_FILE + ".tmp"
        payload = {"version": 1, "updatedAt": _now_iso(), "items": items}
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, LIBRARY_VIDEOS_FILE)


def fetch_youtube_oembed_title(video_id):
    try:
        oembed_url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json"
        req = urllib.request.Request(oembed_url, headers={"User-Agent": "Lexis-Suite/2.0"})
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            meta = json.loads(resp.read().decode("utf-8"))
            title = (meta.get("title") or "").strip()
            if title:
                return title
    except Exception:
        pass
    return ""


def _sanitize_segments(raw_segments):
    if not isinstance(raw_segments, list):
        return None
    cleaned = []
    for seg in raw_segments[:5000]:
        if not isinstance(seg, dict):
            continue
        start = _normalize_float(seg.get("start"), 0.0)
        end = _normalize_float(seg.get("end"), start)
        en = str(seg.get("en") or "").strip()
        pt = str(seg.get("pt") or "").strip()
        if end > start and en:
            cleaned.append({"start": start, "end": end, "en": en, "pt": pt})
    return cleaned


def upsert_library_video(data):
    raw_id = data.get("videoId") or data.get("url") or ""
    video_id = extract_youtube_video_id(raw_id)
    if not video_id:
        return None, "URL ou ID do YouTube invalido."
    explicit_title = (data.get("title") or "").strip()
    url = f"https://www.youtube.com/watch?v={video_id}"
    segments = _sanitize_segments(data.get("segments"))
    now = _now_iso()
    with LIBRARY_VIDEOS_LOCK:
        items = load_library_videos()
        existing = next((it for it in items if it.get("videoId") == video_id), None)
        if existing is not None:
            if explicit_title:
                existing["title"] = explicit_title
            elif str(existing.get("title") or "").startswith("Vídeo YouTube ("):
                auto_title = fetch_youtube_oembed_title(video_id)
                if auto_title:
                    existing["title"] = auto_title
            if segments is not None:
                existing["segments"] = segments
            existing["url"] = url
            existing["updatedAt"] = now
            target = existing
        else:
            resolved_title = explicit_title or fetch_youtube_oembed_title(video_id) or f"Vídeo YouTube ({video_id})"
            target = {
                "id": "yt_" + video_id,
                "videoId": video_id,
                "title": resolved_title,
                "url": url,
                "segments": segments or [],
                "createdAt": now,
                "updatedAt": now,
            }
            items.insert(0, target)
        save_library_videos(items)
        return target, None


def delete_library_video(video_id):
    vid = extract_youtube_video_id(video_id) or (video_id or "").strip()
    if not vid:
        return False
    with LIBRARY_VIDEOS_LOCK:
        items = load_library_videos()
        before = len(items)
        items = [it for it in items if it.get("videoId") != vid and it.get("id") != vid]
        if len(items) == before:
            return False
        save_library_videos(items)
        return True


def load_library_audios():
    with LIBRARY_AUDIOS_LOCK:
        if not os.path.exists(LIBRARY_AUDIOS_FILE):
            return []
        try:
            with open(LIBRARY_AUDIOS_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict) and isinstance(raw.get("items"), list):
                return raw["items"]
            if isinstance(raw, list):
                return raw
            return []
        except Exception:
            return []


def save_library_audios(items):
    with LIBRARY_AUDIOS_LOCK:
        parent = os.path.dirname(os.path.abspath(LIBRARY_AUDIOS_FILE))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = LIBRARY_AUDIOS_FILE + ".tmp"
        payload = {"version": 1, "updatedAt": _now_iso(), "items": items}
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, LIBRARY_AUDIOS_FILE)


def save_uploaded_library_media(raw_bytes, orig_filename, title="", kind="audio"):
    if not raw_bytes:
        return None, "Arquivo vazio."
    safe_orig = os.path.basename(orig_filename or "media.mp3")
    ext = os.path.splitext(safe_orig)[1].lower()
    allowed_exts = {".mp3", ".wav", ".ogg", ".m4a", ".aac", ".flac", ".webm", ".mp4", ".mov"}
    if ext not in allowed_exts:
        ext = ".mp3" if kind == "audio" else ".mp4"
    import hashlib
    digest = hashlib.sha1(raw_bytes[:65536] + str(len(raw_bytes)).encode("utf-8") + safe_orig.encode("utf-8")).hexdigest()[:12]
    media_kind = "video" if kind == "video" else "audio"
    item_id = f"lib_{media_kind}_{digest}"
    stored_name = f"{item_id}{ext}"
    os.makedirs(LIBRARY_MEDIA_DIR, exist_ok=True)
    dest_path = os.path.join(LIBRARY_MEDIA_DIR, stored_name)
    with open(dest_path, "wb") as f:
        f.write(raw_bytes)
    clean_title = (title or "").strip() or os.path.splitext(safe_orig)[0]
    now = _now_iso()
    with LIBRARY_AUDIOS_LOCK:
        items = load_library_audios()
        existing = next((it for it in items if it.get("id") == item_id), None)
        if existing is not None:
            existing["title"] = clean_title
            existing["filename"] = stored_name
            existing["origName"] = safe_orig
            existing["sizeBytes"] = len(raw_bytes)
            existing["kind"] = media_kind
            existing["url"] = f"/library-media/{stored_name}"
            existing["updatedAt"] = now
            target = existing
        else:
            target = {
                "id": item_id,
                "kind": media_kind,
                "title": clean_title,
                "filename": stored_name,
                "origName": safe_orig,
                "sizeBytes": len(raw_bytes),
                "url": f"/library-media/{stored_name}",
                "segments": [],
                "createdAt": now,
                "updatedAt": now,
            }
            items.insert(0, target)
        save_library_audios(items)
        return target, None


def update_library_audio_segments(item_id, raw_segments):
    segments = _sanitize_segments(raw_segments)
    if segments is None:
        return None, "segments invalido"
    with LIBRARY_AUDIOS_LOCK:
        items = load_library_audios()
        existing = next((it for it in items if it.get("id") == item_id), None)
        if existing is None:
            return None, "item_not_found"
        existing["segments"] = segments
        existing["updatedAt"] = _now_iso()
        save_library_audios(items)
        return existing, None


def delete_library_audio(item_id):
    cid = (item_id or "").strip()
    if not cid:
        return False
    with LIBRARY_AUDIOS_LOCK:
        items = load_library_audios()
        target = next((it for it in items if it.get("id") == cid), None)
        if target is None:
            return False
        items = [it for it in items if it.get("id") != cid]
        save_library_audios(items)
    fname = os.path.basename(target.get("filename") or "")
    if fname:
        fpath = os.path.join(LIBRARY_MEDIA_DIR, fname)
        if os.path.exists(fpath):
            try:
                os.remove(fpath)
            except Exception:
                pass
    return True

def get_typesafe_key():
    key = os.environ.get("TYPESAFE_API_KEY", "")
    if key: return key
    env_path = os.path.join(WORKSPACE_DIR, ".env")
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                if "TYPESAFE_API_KEY" in line and "=" in line:
                    m = re.search(r'TYPESAFE_API_KEY=["\']?([^"\'\s]+)["\']?', line)
                    if m: return m.group(1)
    bashrc_path = os.path.expanduser("~/.bashrc")
    if os.path.exists(bashrc_path):
        with open(bashrc_path, "r", encoding="utf-8") as f:
            for line in f:
                if "TYPESAFE_API_KEY" in line and "=" in line:
                    m = re.search(r'TYPESAFE_API_KEY=["\']?([^"\'\s]+)["\']?', line)
                    if m: return m.group(1)
    return ""

def load_jev_cache():
    global JEV_CACHE
    if os.path.exists(JEV_CACHE_FILE):
        try:
            with open(JEV_CACHE_FILE, "r", encoding="utf-8") as f:
                JEV_CACHE = json.load(f)
        except Exception:
            JEV_CACHE = {}
    else:
        JEV_CACHE = {}

def save_jev_cache():
    try:
        os.makedirs(os.path.dirname(JEV_CACHE_FILE), exist_ok=True)
        with LOCK:
            cache_copy = dict(JEV_CACHE)
        _atomic_write_json(JEV_CACHE_FILE, cache_copy, indent=2)
    except Exception as e:
        print(f"⚠️ Erro ao salvar jev_cache: {e}")

def analyze_word_with_jev(word, definition="", sentence=""):
    """
    Julgamento cognitivo instantâneo com TypeSafe Jev (System One):
    - Tipo de Cognato (transparent / false_friend / opaque)
    - Risco de Confusão para Falante de Português (0 a 2)
    - Qualidade da Frase i+1 para Flashcard Anki (0 a 2)
    - Gancho Mnemônico Recomendado
    """
    w_clean = (word or "").strip().lower()
    if not w_clean:
        return None
    if w_clean in JEV_CACHE:
        return JEV_CACHE[w_clean]

    key = get_typesafe_key()
    if not key:
        return None

    try:
        from typesafe_sdk import TypeSafeClient, Choice, Score
        client = TypeSafeClient(api_key=key)
        state = {
            "word": word,
            "definition": definition or "",
            "example_sentence": sentence or ""
        }
        res = client.system_one(
            state=state,
            questions={
                "cognate_type": Choice(
                    instructions="Classify this English word regarding its relationship to Brazilian Portuguese vocabulary.",
                    criteria={
                        "transparent": "Transparent cognate (orthography and meaning directly match Portuguese, e.g. communication ~ comunicação)",
                        "false_friend": "False cognate / false friend (looks like a Portuguese word but means something completely different, e.g. actually does NOT mean atualmente; pretend does NOT mean pretender)",
                        "opaque": "Opaque root with no direct lexical twin in Portuguese"
                    }
                ),
                "confusion_risk": Score(
                    instructions="Rate the likelihood that a Brazilian learner will misunderstand this word without explicit warning.",
                    criteria=[
                        "Low risk: transparent, intuitive, or standard straightforward vocabulary",
                        "Moderate risk: subtle nuance or less common usage",
                        "High risk: dangerous trap, false friend, or counterintuitive preposition/grammar"
                    ]
                ),
                "sentence_quality": Score(
                    instructions="Rate how effectively the example sentence demonstrates the meaning of the target word for spaced repetition (i+1).",
                    criteria=[
                        "Weak: vague sentence where many unrelated words could fit equally well",
                        "Good: clear context, grammatically sound and accessible",
                        "Optimal: vivid context that makes the specific meaning unambiguous"
                    ]
                ),
                "pedagogical_hook": Choice(
                    instructions="Select the most effective memory anchor strategy for this word.",
                    criteria={
                        "latin_root": "Direct connection to a Latin/Portuguese root word",
                        "contrast_warning": "Warning about false cognate or misleading false friend",
                        "vivid_scene": "Visual scene or physical action anchor",
                        "usage_pattern": "Specific preposition, colocation or syntactic phrase pattern"
                    }
                )
            }
        )
        answers = res.answers
        cog = answers.get("cognate_type")
        risk = answers.get("confusion_risk")
        sent_q = answers.get("sentence_quality")
        hook = answers.get("pedagogical_hook")

        result_data = {
            "word": word,
            "cognate_type": cog.choice if cog else "opaque",
            "cognate_confidence": round(cog.confidence, 2) if cog else 0.5,
            "cognate_probabilities": cog.probabilities if cog else {},
            "confusion_risk": round(risk.score if hasattr(risk, 'score') else getattr(risk, 'level', 0.5), 2) if risk else 0.5,
            "sentence_quality": round(sent_q.score if hasattr(sent_q, 'score') else getattr(sent_q, 'level', 1.0), 2) if sent_q else 1.0,
            "pedagogical_hook": hook.choice if hook else "vivid_scene"
        }
        with LOCK:
            JEV_CACHE[w_clean] = result_data
        save_jev_cache()
        return result_data
    except Exception as e:
        print(f"⚠️ Erro em analyze_word_with_jev: {e}")
        return None

def curate_best_sentence_with_jev(word, candidate_sentences, definition=""):
    """
    Curador cognitivo de frases i+1 com TypeSafe Jev (System One):
    Quando há múltiplos candidatos de frases (ex: Mairo Vergara vs MWLD),
    o Jev julga qual é a frase pedagogicamente superior para o flashcard Anki.
    """
    if not candidate_sentences:
        return None
    if len(candidate_sentences) == 1:
        return candidate_sentences[0]

    w_clean = (word or "").strip().lower()
    cache_key = f"__curated_{w_clean}"
    if cache_key in JEV_CACHE:
        cached_en = JEV_CACHE[cache_key].get("chosen_en")
        for cand in candidate_sentences:
            if cand.get("en", "").strip() == cached_en:
                return cand

    key = get_typesafe_key()
    if not key:
        return candidate_sentences[0]

    # Avaliar os top 4 candidatos
    cands_to_evaluate = candidate_sentences[:4]
    try:
        from typesafe_sdk import TypeSafeClient, Choice
        client = TypeSafeClient(api_key=key)

        criteria = {}
        for idx, cand in enumerate(cands_to_evaluate):
            clean_s = re.sub(r'<[^>]+>', '', cand.get("en", "")).strip()
            src = cand.get("source", "Acervo")
            criteria[f"cand_{idx}"] = f"Candidate {idx+1}: \"{clean_s}\" (Source: {src})"

        state = {
            "target_word": word,
            "definition": definition or "",
            "candidate_sentences": [re.sub(r'<[^>]+>', '', c.get("en", "")).strip() for c in cands_to_evaluate]
        }

        res = client.system_one(
            state=state,
            questions={
                "best_sentence": Choice(
                    instructions=(
                        f"Choose the optimal example sentence to create an Anki flashcard for learning the English word '{word}'. "
                        "Pick the sentence with the most natural, vivid, and unambiguous context where the word's meaning is clearest to an adult language learner."
                    ),
                    criteria=criteria
                )
            }
        )
        choice = res.answers.get("best_sentence")
        if choice and choice.choice in criteria:
            sel_idx = int(choice.choice.replace("cand_", ""))
            best_cand = cands_to_evaluate[sel_idx]
            print(f"✨ Jev Curador escolheu frase {sel_idx+1} para '{word}': \"{best_cand.get('en')}\" (Confiança: {choice.confidence:.2f})")
            with LOCK:
                JEV_CACHE[cache_key] = {
                    "chosen_en": best_cand.get("en", "").strip(),
                    "confidence": choice.confidence,
                    "model": getattr(res, "model", "jev-latest")
                }
            save_jev_cache()
            return best_cand
    except Exception as e:
        print(f"⚠️ Aviso no Jev Curador de Frases para '{word}': {e}")

    return candidate_sentences[0]

def invoke_anki(action, **params):
    payload = json.dumps({"action": action, "params": params, "version": 6}).encode("utf-8")
    req = urllib.request.Request(ANKI_URL, payload, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        res = json.loads(resp.read().decode("utf-8"))
        if res.get("error"):
            raise RuntimeError(f"Erro no AnkiConnect ({action}): {res['error']}")
        return res.get("result")

def load_translations_cache():
    global TRANSLATIONS_CACHE
    if os.path.exists(TRANS_CACHE_FILE):
        try:
            with open(TRANS_CACHE_FILE, "r", encoding="utf-8") as f:
                TRANSLATIONS_CACHE = _DirtyDict(json.load(f))
        except Exception:
            _quarantine_corrupt_file(TRANS_CACHE_FILE)
            TRANSLATIONS_CACHE = _DirtyDict()
    else:
        TRANSLATIONS_CACHE = _DirtyDict()
    TRANSLATIONS_CACHE.dirty = False

def save_translations_cache(force=False):
    if not force and not getattr(TRANSLATIONS_CACHE, "dirty", True):
        return
    try:
        os.makedirs(os.path.dirname(TRANS_CACHE_FILE), exist_ok=True)
        with LOCK:
            cache_copy = dict(TRANSLATIONS_CACHE)
            if hasattr(TRANSLATIONS_CACHE, "dirty"):
                TRANSLATIONS_CACHE.dirty = False
        _atomic_write_json(TRANS_CACHE_FILE, cache_copy)
    except Exception as e:
        if hasattr(TRANSLATIONS_CACHE, "dirty"):
            TRANSLATIONS_CACHE.dirty = True
        print(f"Erro ao salvar translation cache: {e}")

def translate_to_pt_sync(text):
    if not text or not text.strip():
        return ""
    text_clean = text.strip()
    if text_clean in TRANSLATIONS_CACHE:
        cached = TRANSLATIONS_CACHE[text_clean]
        if cached and cached.strip().lower() != text_clean.lower():
            return cached

    # Tier 1: Google Chrome Dict API (Super rápido, estável, sem bloqueio 429)
    try:
        url = "https://clients5.google.com/translate_a/t?client=dict-chrome-ex&sl=en&tl=pt&q=" + urllib.parse.quote(text_clean)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, list) and len(data) > 0:
                res_pt = data[0] if isinstance(data[0], str) else data[0][0]
                if res_pt and res_pt.strip() and res_pt.strip().lower() != text_clean.lower():
                    clean_res = res_pt.strip()
                    TRANSLATIONS_CACHE[text_clean] = clean_res
                    return clean_res
    except Exception:
        pass

    # Tier 2: MyMemory API Fallback
    try:
        url = "https://api.mymemory.translated.net/get?q=" + urllib.parse.quote(text_clean) + "&langpair=en|pt"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            d = json.loads(resp.read().decode("utf-8"))
            res_pt = d.get("responseData", {}).get("translatedText", "")
            if res_pt and res_pt.strip() and res_pt.strip().lower() != text_clean.lower() and not res_pt.startswith("MYMEMORY WARNING"):
                clean_res = res_pt.strip()
                TRANSLATIONS_CACHE[text_clean] = clean_res
                return clean_res
    except Exception:
        pass

    # Tier 3: gtx API Fallback
    try:
        url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=pt&dt=t&q=" + urllib.parse.quote(text_clean)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            res_pt = "".join([segment[0] for segment in data[0] if segment and segment[0]]).strip()
            if res_pt and res_pt.lower() != text_clean.lower():
                TRANSLATIONS_CACHE[text_clean] = res_pt
                return res_pt
    except Exception:
        pass

    return ""

def translation_worker():
    """Worker em thread separada para não bloquear NENHUMA requisição do usuário."""
    last_save = time.time()
    while True:
        try:
            item = TRANSLATE_QUEUE.get(timeout=2.0)
            if item and item not in TRANSLATIONS_CACHE:
                translate_to_pt_sync(item)
                if time.time() - last_save > 5.0:
                    save_translations_cache()
                    last_save = time.time()
            TRANSLATE_QUEUE.task_done()
        except queue.Empty:
            if time.time() - last_save > 10.0:
                save_translations_cache()
                last_save = time.time()
        except Exception:
            pass

def load_knowledge_map():
    global KNOWLEDGE_MAP
    if PERSISTENT_DATA_DIR:
        os.makedirs(PERSISTENT_DATA_DIR, exist_ok=True)
        if not os.path.exists(MAP_FILE) and os.path.exists(SEED_MAP_FILE):
            try:
                with open(SEED_MAP_FILE, "r", encoding="utf-8") as src_f:
                    seed_payload = src_f.read()
                tmp_seed = MAP_FILE + ".seed.tmp"
                with open(tmp_seed, "w", encoding="utf-8") as dst_f:
                    dst_f.write(seed_payload)
                os.replace(tmp_seed, MAP_FILE)
            except Exception as e_seed:
                print(f"[AVISO] Falha ao inicializar seed em LEXIS_DATA_DIR: {e_seed}")
    target_path = MAP_FILE if os.path.exists(MAP_FILE) else SEED_MAP_FILE
    if not os.path.exists(target_path):
        KNOWLEDGE_MAP = {"usuario": "Lucas", "mapa_vocabulario": {}, "estatisticas": {}}
        return
    with open(target_path, "r", encoding="utf-8") as f:
        KNOWLEDGE_MAP = json.load(f)
    if PERSISTENT_DATA_DIR and os.path.exists(MAP_FILE) and os.path.exists(SEED_MAP_FILE) and os.path.abspath(MAP_FILE) != os.path.abspath(SEED_MAP_FILE):
        try:
            with open(SEED_MAP_FILE, "r", encoding="utf-8") as sf:
                seed_data = json.load(sf)
            if merge_vocabulary_maps(KNOWLEDGE_MAP.setdefault("mapa_vocabulario", {}), seed_data.get("mapa_vocabulario", {})) > 0:
                save_knowledge_map_memory()
        except Exception:
            pass

def save_knowledge_map_memory():
    """Atualiza as estatísticas em memória instantaneamente (0.02ms) e marca para flush em disco."""
    global SAVE_DIRTY
    with LOCK:
        KNOWLEDGE_MAP["ultima_atualizacao"] = datetime.now().isoformat()
        total_conhecidas = 0
        total_estudo = 0
        total_desc = 0
        total_duvida = 0
        for t_data in KNOWLEDGE_MAP.get("mapa_vocabulario", {}).values():
            for ac in t_data.get("acepcoes", []):
                st = ac.get("status")
                if st == "conhecido": total_conhecidas += 1
                elif st == "em_estudo": total_estudo += 1
                elif st == "desconhecido": total_desc += 1
                elif st == "duvida": total_duvida += 1

        KNOWLEDGE_MAP["estatisticas"] = {
            "total_termos": len(KNOWLEDGE_MAP.get("mapa_vocabulario", {})),
            "acepcoes_conhecidas": total_conhecidas,
            "acepcoes_em_estudo": total_estudo,
            "acepcoes_desconhecidas": total_desc,
            "acepcoes_duvida": total_duvida
        }
        SAVE_DIRTY = True

def merge_vocabulary_maps(target_vocab, incoming_vocab):
    """Realiza merge profundo (por sentido_id e confirmado_em) sem perder card_id ou enriquecimentos."""
    updated_count = 0
    for w, inc_item in (incoming_vocab or {}).items():
        if w not in target_vocab:
            target_vocab[w] = dict(inc_item)
            updated_count += 1
            continue
        cur_item = target_vocab[w]
        acs_by_id = {}
        for ac in cur_item.get("acepcoes", []):
            sid = ac.get("sentido_id") or f"{w}_default"
            acs_by_id[sid] = dict(ac)
        word_changed = False
        for ac in inc_item.get("acepcoes", []):
            sid = ac.get("sentido_id") or f"{w}_default"
            if sid not in acs_by_id:
                acs_by_id[sid] = dict(ac)
                word_changed = True
            else:
                cur_ac = acs_by_id[sid]
                t_cur = cur_ac.get("confirmado_em") or ""
                t_new = ac.get("confirmado_em") or ""
                if t_new >= t_cur and ac.get("status") and ac.get("status") != cur_ac.get("status"):
                    cur_ac["status"] = ac["status"]
                    if t_new:
                        cur_ac["confirmado_em"] = t_new
                    word_changed = True
                for field in ("card_id", "injetado_em", "definicao", "definicao_pt", "frase_i1", "frase_exemplo", "frase_pt", "ipa", "audio_url", "mairo_audio", "pos"):
                    if ac.get(field) and not cur_ac.get(field):
                        cur_ac[field] = ac[field]
                        word_changed = True
        ac_list = list(acs_by_id.values())
        cur_item["acepcoes"] = ac_list
        statuses = [a.get("status") for a in ac_list]
        new_general = (
            "desconhecido" if "desconhecido" in statuses else
            "duvida" if "duvida" in statuses else
            "em_estudo" if "em_estudo" in statuses else
            "conhecido"
        )
        if cur_item.get("status_geral") != new_general:
            cur_item["status_geral"] = new_general
            word_changed = True
        if word_changed:
            updated_count += 1
    return updated_count

def _flush_knowledge_map_once(sibling_dirs):
    """Serializa sob lock e grava fora do lock; so limpa SAVE_DIRTY apos commit bem-sucedido."""
    global SAVE_DIRTY
    with LOCK:
        SAVE_DIRTY = False
        payload_str = json.dumps(KNOWLEDGE_MAP, ensure_ascii=False, indent=2)
    try:
        targets = [MAP_FILE]
        for sdir in sibling_dirs:
            if os.path.isdir(sdir) and os.path.abspath(sdir) != os.path.abspath(WORKSPACE_DIR):
                targets.append(os.path.join(sdir, "knowledge_map_english.json"))
        for target in targets:
            with _ATOMIC_SEQ_LOCK:
                _ATOMIC_SEQ[0] += 1
                seq = _ATOMIC_SEQ[0]
            tmp = f"{target}.{os.getpid()}.{seq}.tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(payload_str)
                    f.flush()
                    try:
                        os.fsync(f.fileno())
                    except OSError:
                        pass
                os.replace(tmp, target)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
        return True
    except Exception as e:
        with LOCK:
            SAVE_DIRTY = True
        print(f"Erro ao salvar knowledge_map no disco (nova tentativa agendada): {e}")
        return False


def _final_flush():
    """Flush sincrono no encerramento para nao perder mutacoes ja confirmadas ao cliente."""
    sibling_dirs = [
        os.path.abspath(os.path.join(WORKSPACE_DIR, "..", "anki_cards")),
        os.path.abspath(os.path.join(WORKSPACE_DIR, "..", "lexis-app"))
    ]
    try:
        if SAVE_DIRTY:
            _flush_knowledge_map_once(sibling_dirs)
        save_translations_cache()
    except Exception as e:
        print(f"Erro no flush final: {e}")


def disk_saver_worker():
    """Worker de persistencia em disco em segundo plano (evita lag de I/O em cliques) e espelhamento entre pastas."""
    sibling_dirs = [
        os.path.abspath(os.path.join(WORKSPACE_DIR, "..", "anki_cards")),
        os.path.abspath(os.path.join(WORKSPACE_DIR, "..", "lexis-app"))
    ]
    failures = 0
    while True:
        time.sleep(1.0 if failures == 0 else min(30.0, 2.0 * failures))
        if SAVE_DIRTY:
            failures = 0 if _flush_knowledge_map_once(sibling_dirs) else failures + 1


def index_mwld():
    global MWLD_ENTRIES, MWLD_BY_SUBDECK, MWLD_BY_WORD
    if not os.path.exists(MWLD_FILE):
        print(f"❌ Arquivo {MWLD_FILE} não encontrado!")
        return

    print("📖 Indexando acervo MWLD (66k notas)...")
    t0 = time.time()
    by_subdeck = {}
    by_word = {}
    entries = []

    with open(MWLD_FILE, "r", encoding="utf-8") as f:
        for idx, line in enumerate(f):
            if line.startswith("#") or not line.strip(): continue
            parts = line.split("\t")
            if len(parts) >= 12:
                deck_full = parts[1]
                subdeck = deck_full.split("::")[-1] if "::" in deck_full else deck_full
                note_id = parts[2].strip()
                word = parts[4].strip()
                pos = parts[5].strip()
                ipa = parts[6].strip()
                audio_url = parts[7].strip()
                def_en = parts[9].strip()
                ex1 = parts[11].strip() if len(parts) > 11 else ""
                ex2 = parts[13].strip() if len(parts) > 13 else ""

                entry = {
                    "id": f"{word}_{subdeck}_{idx}",
                    "note_id": note_id,
                    "subdeck": subdeck,
                    "word": word,
                    "pos": pos,
                    "ipa": ipa,
                    "audio_url": audio_url,
                    "definition_en": def_en,
                    "example_1": ex1,
                    "example_2": ex2
                }
                entries.append(entry)
                if subdeck not in by_subdeck:
                    by_subdeck[subdeck] = []
                by_subdeck[subdeck].append(entry)

                w_lower = word.lower().strip()
                if w_lower not in by_word:
                    by_word[w_lower] = []
                by_word[w_lower].append(entry)

    MWLD_ENTRIES = entries
    MWLD_BY_SUBDECK = by_subdeck
    MWLD_BY_WORD = by_word
    print(f"✓ {len(entries)} acepções indexadas em {time.time()-t0:.2f}s across {len(by_subdeck)} subdecks ({len(by_word)} palavras únicas)!")

def index_structures():
    global STRUCTURES_BY_SUBDECK, MWLD_ENTRIES, MWLD_BY_SUBDECK, MWLD_BY_WORD
    if not os.path.exists(STRUCTURES_FILE):
        print(f"⚠️ Arquivo de estruturas não encontrado em {STRUCTURES_FILE}")
        return

    print("🧩 Indexando Estruturas Nativas (Phrasal Verbs, Collocations, Idioms)...")
    t0 = time.time()
    try:
        with open(STRUCTURES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        total_loaded = 0
        for sdeck, items in data.items():
            STRUCTURES_BY_SUBDECK[sdeck] = items
            MWLD_BY_SUBDECK[sdeck] = items
            MWLD_ENTRIES.extend(items)
            total_loaded += len(items)

            for item in items:
                w_lower = item["word"].lower().strip()
                if w_lower not in MWLD_BY_WORD:
                    MWLD_BY_WORD[w_lower] = []
                MWLD_BY_WORD[w_lower].append(item)

        print(f"✓ {total_loaded} estruturas nativas indexadas em {time.time()-t0:.2f}s nos subdecks: {list(data.keys())}!")
    except Exception as e:
        print(f"❌ Erro ao indexar estruturas: {e}")

def load_mairo_sentences():
    global MAIRO_SENTENCES_BY_KEYWORD, MAIRO_SENTENCES_BY_WORD
    if not os.path.exists(ANKI_DB_PATH):
        print(f"⚠️ Banco do Anki não encontrado em {ANKI_DB_PATH}")
        return

    t0 = time.time()
    conn = None
    tmp_path = None
    try:
        try:
            conn = sqlite3.connect(f"file:{ANKI_DB_PATH}?mode=ro", uri=True, timeout=2.0)
            c = conn.cursor()
            c.execute("SELECT id, name FROM decks")
        except sqlite3.OperationalError:
            import shutil, tempfile
            with tempfile.NamedTemporaryFile(suffix='.anki2', delete=False) as tf:
                tmp_path = tf.name
            shutil.copyfile(ANKI_DB_PATH, tmp_path)
            conn = sqlite3.connect(tmp_path)
            c = conn.cursor()
            c.execute("SELECT id, name FROM decks")

        target_did = None
        for did, name in c.fetchall():
            if "Sentenças por Assunto" in name:
                target_did = did
                break

        if not target_did:
            print("⚠️ Baralho 'Sentenças por Assunto' não encontrado no Anki SQLite.")
            return

        c.execute("SELECT n.id, n.flds, n.tags FROM cards c JOIN notes n ON c.nid = n.id WHERE c.did = ?", (target_did,))
        rows = c.fetchall()

        by_kw = {}
        by_w = {}

        for nid, flds, tags in rows:
            parts = flds.split("\x1f")
            front = parts[0]
            back = parts[1] if len(parts) > 1 else ""

            # Extrair áudio
            m_audio = re.search(r'\[sound:([^\]]+)\]', front)
            audio = m_audio.group(1) if m_audio else ""
            clean_front = re.sub(r'\[sound:[^\]]+\]', '', front).strip()
            clean_front = re.sub(r'<[^>]+>', ' ', clean_front)
            clean_front = ' '.join(clean_front.split())

            # Extrair tradução PT do verso
            m_pt = re.findall(r'<i>(.*?)</i>', back)
            pt_sentence = ""
            for cand in m_pt:
                if "<img" in cand: continue
                cand_clean = re.sub(r'<[^>]+>', ' ', cand).strip()
                cand_clean = ' '.join(cand_clean.split())
                if len(cand_clean) > len(pt_sentence):
                    pt_sentence = cand_clean

            # Extrair tema
            m_tema = re.search(r'tema::([^\s]+)', tags)
            theme = m_tema.group(1).replace("_", " ").title() if m_tema else "Geral"

            sent_obj = {
                "nid": nid,
                "en": clean_front,
                "pt": pt_sentence,
                "audio": audio,
                "theme": theme,
                "source": "Mairo Vergara"
            }

            # Palavra-chave destacada em <b>
            keywords = re.findall(r'<b>(.*?)</b>', front, re.IGNORECASE)
            for kw in keywords:
                kw_clean = re.sub(r'<[^>]+>', '', kw).strip().lower()
                if kw_clean:
                    if kw_clean not in by_kw:
                        by_kw[kw_clean] = []
                    if len(by_kw[kw_clean]) < 8:
                        by_kw[kw_clean].append(sent_obj)

            # Vocábulos na frase
            tokens = set(re.findall(r'[a-zA-Z]+', clean_front.lower()))
            for tok in tokens:
                if len(tok) >= 3:
                    if tok not in by_w:
                        by_w[tok] = []
                    if len(by_w[tok]) < 8:
                        by_w[tok].append(sent_obj)

        MAIRO_SENTENCES_BY_KEYWORD = by_kw
        MAIRO_SENTENCES_BY_WORD = by_w
        print(f"✓ {len(rows)} sentenças do Mairo Vergara indexadas em {time.time()-t0:.2f}s ({len(by_kw)} termos destacados, {len(by_w)} vocábulos contextuais)!")
    except Exception as e:
        print(f"⚠️ Erro ao indexar sentenças do Mairo Vergara: {e}")
    finally:
        if conn:
            try: conn.close()
            except: pass
        if tmp_path and os.path.exists(tmp_path):
            try: os.remove(tmp_path)
            except: pass

def get_mairo_sentences_for_word(w, limit=6):
    w_low = w.lower().strip()
    res = []
    seen_nids = set()
    for s in MAIRO_SENTENCES_BY_KEYWORD.get(w_low, []):
        if s["nid"] not in seen_nids:
            seen_nids.add(s["nid"])
            res.append(s)
    for s in MAIRO_SENTENCES_BY_WORD.get(w_low, []):
        if s["nid"] not in seen_nids:
            seen_nids.add(s["nid"])
            res.append(s)
        if len(res) >= limit:
            break
    return res[:limit]

BASIC_STOPWORDS = {
    "a", "an", "the", "i", "you", "he", "she", "it", "we", "they", "me", "him", "her", "us", "them",
    "my", "your", "his", "her", "our", "their", "this", "that", "these", "those",
    "in", "on", "at", "to", "for", "with", "by", "from", "of", "about", "into", "through", "after", "over", "between", "under", "without", "before", "up", "down", "out", "off",
    "and", "but", "or", "so", "because", "if", "when", "as", "while", "than",
    "be", "am", "is", "are", "was", "were", "been", "being", "have", "has", "had", "having", "do", "does", "did", "doing", "done",
    "can", "could", "will", "would", "shall", "should", "may", "might", "must", "cannot", "cant", "wont", "dont", "didnt",
    "not", "no", "yes", "all", "some", "any", "very", "too", "also", "just", "more", "most", "now", "then", "here", "there",
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "twenty", "thirty", "fifty", "hundred", "thousand",
    "mr", "mrs", "ms", "dr", "sir", "madam", "ok", "okay",
    "s", "t", "d", "m", "re", "ve", "ll", "neither", "either"
}

IRREGULAR_MAP = {
    "was": "be", "were": "be", "is": "be", "are": "be", "am": "be", "been": "be", "being": "be",
    "has": "have", "had": "have", "having": "have", "did": "do", "does": "do", "done": "do",
    "went": "go", "gone": "go", "goes": "go", "said": "say", "says": "say",
    "made": "make", "makes": "make", "got": "get", "gets": "get", "gotten": "get",
    "knew": "know", "known": "know", "knows": "know",
    "thought": "think", "thinks": "think", "took": "take", "taken": "take", "takes": "take",
    "saw": "see", "seen": "see", "sees": "see", "came": "come", "comes": "come",
    "gave": "give", "given": "give", "gives": "give", "found": "find", "finds": "find",
    "told": "tell", "tells": "tell", "felt": "feel", "feels": "feel",
    "left": "leave", "leaves": "leave", "brought": "bring", "brings": "bring",
    "began": "begin", "begun": "begin", "begins": "begin", "kept": "keep", "keeps": "keep",
    "held": "hold", "holds": "hold", "wrote": "write", "written": "write", "writes": "write",
    "stood": "stand", "stands": "stand", "heard": "hear", "hears": "hear",
    "let": "let", "lets": "let", "set": "set", "sets": "set",
    "met": "meet", "meets": "meet", "run": "run", "ran": "run", "runs": "run",
    "paid": "pay", "pays": "pay", "sat": "sit", "sits": "sit",
    "spoke": "speak", "spoken": "speak", "speaks": "speak",
    "fell": "fall", "fallen": "fall", "falls": "fall",
    "caught": "catch", "catches": "catch", "drove": "drive", "driven": "drive", "drives": "drive",
    "won": "win", "wins": "win", "built": "build", "builds": "build",
    "children": "child", "used": "use", "uses": "use"
}

def get_word_lemmas(w):
    w = (w or "").lower().strip()
    if not w: return []
    res = [w]
    if w in IRREGULAR_MAP:
        res.append(IRREGULAR_MAP[w])
    if w.endswith("ly") and len(w) > 4:
        res.append(w[:-2])
        if w.endswith("ily"): res.append(w[:-3] + "y")
    if w.endswith("ed") and len(w) > 3:
        res.append(w[:-2])
        res.append(w[:-1])
    if w.endswith("ing") and len(w) > 4:
        res.append(w[:-3])
        res.append(w[:-3] + "e")
    if w.endswith("es") and len(w) > 3:
        res.append(w[:-2])
        res.append(w[:-1])
    elif w.endswith("s") and len(w) > 3 and not w.endswith("ss"):
        res.append(w[:-1])
    return list(dict.fromkeys(res))

def get_word_mwld_tier(w):
    entries = MWLD_BY_WORD.get((w or "").lower(), [])
    tiers = [e["subdeck"] for e in entries if e.get("subdeck")]
    if not tiers: return None
    def parse_t(t):
        try: return int(t.replace("k", ""))
        except: return 999
    return min([parse_t(t) for t in tiers])

def get_user_vocab_profile():
    known_set = set()
    unknown_set = set()
    for term, data in KNOWLEDGE_MAP.get("mapa_vocabulario", {}).items():
        st = data.get("status_geral")
        if st == "conhecido": known_set.add(term.lower())
        elif st in ("desconhecido", "duvida"): unknown_set.add(term.lower())
        for ac in data.get("acepcoes", []):
            ac_st = ac.get("status")
            if ac_st == "conhecido": known_set.add(term.lower())
            elif ac_st in ("desconhecido", "duvida"): unknown_set.add(term.lower())
    return known_set, unknown_set

def is_word_known_to_user(w, target_word, known_set, unknown_set):
    w_clean = re.sub(r"[^a-zA-Z]", "", w).lower()
    if not w_clean: return True, "empty"
    lemmas = get_word_lemmas(w_clean)

    target_clean = re.sub(r"[^a-zA-Z\s]", "", target_word or "").lower()
    target_tokens = target_clean.split()
    target_lemmas = []
    for tt in target_tokens:
        target_lemmas.extend(get_word_lemmas(tt))
    if any(l in target_lemmas for l in lemmas):
        return True, "target"

    if any(l in BASIC_STOPWORDS for l in lemmas):
        return True, "stopword"
    if any(l in known_set for l in lemmas):
        return True, "user_known"
    if any(l in unknown_set for l in lemmas):
        return False, "user_unknown"

    best_tier = None
    for l in lemmas:
        t = get_word_mwld_tier(l)
        if t is not None:
            if best_tier is None or t < best_tier:
                best_tier = t

    if best_tier is None:
        return False, "unindexed"
    if best_tier <= 1:
        return True, f"tier_{best_tier}k"
    else:
        return False, f"tier_{best_tier}k_unlearned"

def evaluate_sentence_i1(sentence, target_word, known_set=None, unknown_set=None):
    if not sentence or not isinstance(sentence, str):
        return 999, ["empty"], False
    if known_set is None or unknown_set is None:
        known_set, unknown_set = get_user_vocab_profile()

    clean = re.sub(r"<[^>]+>", " ", sentence)
    clean = re.sub(r"\[sound:[^\]]+\]", "", clean)
    clean = re.sub(r"&nbsp;", " ", clean)
    clean = re.sub(r"\[.*?\]", " ", clean)
    tokens = re.findall(r"\b[a-zA-Z]+\b", clean)
    if len(tokens) < 3:
        return 999, ["fragment"], False

    unknowns = []
    for tok in tokens:
        known, reason = is_word_known_to_user(tok, target_word, known_set, unknown_set)
        if not known:
            unknowns.append((tok, reason))

    extra_count = len(unknowns)
    is_strict = (extra_count == 0 and 3 <= len(tokens) <= 18)
    return extra_count, unknowns, is_strict

def is_valid_i1_sentence(frase, target_word=None):
    if not frase or not isinstance(frase, str):
        return False
    clean = re.sub(r'<[^>]+>', ' ', frase).strip()
    clean = re.sub(r'\[sound:[^\]]+\]', '', clean).strip()
    clean = ' '.join(clean.split())
    if clean in ("—", "-", "...", ""):
        return False
    if "was very important for us" in clean.lower():
        return False
    words = clean.split()
    if len(words) < 3:
        return False
    if target_word:
        cnt, _, is_strict = evaluate_sentence_i1(frase, target_word)
        return is_strict
    return True

def is_valid_definition(d):
    if not d or not isinstance(d, str):
        return False
    clean = re.sub(r'<[^>]+>', ' ', d).strip()
    clean = ' '.join(clean.split())
    if clean in ("—", "-", "...", ""):
        return False
    if "Acepção complexa suspensa temporariamente" in clean:
        return False
    if "Palavra intrusa identificada no contexto de" in clean:
        return False
    if "Acepção intrusa em" in clean:
        return False
    return len(clean) >= 5

def get_term_candidates(termo):
    t_clean = re.sub(r'\(.*?\)', '', termo or "").strip().lower()
    cands = [termo.strip().lower(), t_clean]
    if t_clean.endswith('ies'):
        cands.append(t_clean[:-3] + 'y')
    elif t_clean.endswith('es'):
        cands.append(t_clean[:-2])
        cands.append(t_clean[:-1])
    elif t_clean.endswith('s') and len(t_clean) > 3:
        cands.append(t_clean[:-1])
    if t_clean.endswith('ed'):
        cands.append(t_clean[:-2])
        cands.append(t_clean[:-1])
    if t_clean.endswith('ing'):
        cands.append(t_clean[:-3])
        cands.append(t_clean[:-3] + 'e')
    return list(dict.fromkeys([c for c in cands if c]))

CURATED_I1_SENTENCES = {
    "trial": {
        "frase": "The trial will begin next week.",
        "frase_pt": "O julgamento vai começar na próxima semana."
    },
    "perhaps": {
        "frase": "Perhaps you can help me with this.",
        "frase_pt": "Talvez você possa me ajudar com isso."
    },
    "these": {
        "frase": "These are my new books.",
        "frase_pt": "Estes são meus novos livros."
    },
    "those": {
        "frase": "Those people are waiting outside.",
        "frase_pt": "Aquelas pessoas estão esperando lá fora."
    },
    "lawyer": {
        "frase": "You should talk to a lawyer.",
        "frase_pt": "Você deveria falar com um advogado."
    },
    "shareholders": {
        "frase": "The company gave money to all shareholders.",
        "frase_pt": "A empresa deu dinheiro para todos os acionistas."
    },
    "proxy votes": {
        "frase": "People who cannot be here can send proxy votes.",
        "frase_pt": "Pessoas que não puderem estar aqui podem enviar votos por procuração."
    },
    "geranium": {
        "frase": "She put a red geranium in the room.",
        "frase_pt": "Ela colocou um gerânio vermelho no quarto."
    },
    "late summer": {
        "frase": "We like to stay home in late summer.",
        "frase_pt": "Nós gostamos de ficar em casa no final do verão."
    },
    "harpsichordist": {
        "frase": "A harpsichordist plays old music.",
        "frase_pt": "Um cravista toca música antiga."
    },
    "bach": {
        "frase": "He likes to listen to the music of Bach.",
        "frase_pt": "Ele gosta de ouvir a música de Bach."
    },
    "fielders": {
        "frase": "The fielders took the ball quickly.",
        "frase_pt": "Os defensores pegaram a bola rapidamente."
    },
    "hitters": {
        "frase": "Good hitters make many runs in the game.",
        "frase_pt": "Bons batedores fazem muitas corridas no jogo."
    },
    "poach": {
        "frase": "She likes to poach food in hot water.",
        "frase_pt": "Ela gosta de pochar comida em água quente."
    },
    "swollen": {
        "frase": "His eye was swollen after he fell.",
        "frase_pt": "O olho dele ficou inchado depois que ele caiu."
    },
    "lymph nodes": {
        "frase": "The doctor felt the lymph nodes in his body.",
        "frase_pt": "O médico apalpou os gânglios linfáticos em seu corpo."
    },
    "awl": {
        "frase": "He used an awl to make a small hole.",
        "frase_pt": "Ele usou um furador para fazer um pequeno furo."
    },
    "stronghold": {
        "frase": "The city was a strong stronghold in the war.",
        "frase_pt": "A cidade era uma fortaleza forte na guerra."
    },
    "border": {
        "frase": "Our car was at the country border.",
        "frase_pt": "Nosso carro estava na fronteira do país."
    },
    "shockproof": {
        "frase": "This watch has a shockproof glass.",
        "frase_pt": "Este relógio tem um vidro à prova de choque."
    },
    "harbor": {
        "frase": "Do not harbor bad feelings toward others.",
        "frase_pt": "Não alimente ressentimentos em relação aos outros."
    },
    "hilt": {
        "frase": "His hand was on the hilt.",
        "frase_pt": "A mão dele estava no punho.",
        "def_en": "the handle of a sword, dagger, or tool",
        "def_pt": "o cabo de uma espada, adaga ou ferramenta"
    },
    "onto": {
        "frase": "Put the book onto the table.",
        "frase_pt": "Coloque o livro sobre a mesa.",
        "def_en": "to a position on or upon",
        "def_pt": "para uma posição sobre ou em cima"
    },
    "upon": {
        "frase": "The book was upon the table.",
        "frase_pt": "O livro estava sobre a mesa.",
        "def_en": "on or above something",
        "def_pt": "sobre ou em cima de algo"
    },
    "which": {
        "frase": "Which book do you want to read?",
        "frase_pt": "Qual livro você quer ler?"
    },
    "include": {
        "frase": "Does the price include breakfast?",
        "frase_pt": "O preço inclui café da manhã?"
    },
    "continue": {
        "frase": "We will continue our work next week.",
        "frase_pt": "Nós continuaremos nosso trabalho na próxima semana."
    },
    "president": {
        "frase": "The president spoke to the nation.",
        "frase_pt": "O presidente falou para a nação."
    },
    "policy": {
        "frase": "The company has a good policy.",
        "frase_pt": "A empresa tem uma boa política."
    },
    "road": {
        "frase": "We walked on the open road.",
        "frase_pt": "Nós caminhamos pela estrada aberta."
    },
    "join": {
        "frase": "Would you like to join our group?",
        "frase_pt": "Você gostaria de se juntar ao nosso grupo?"
    },
    "itself": {
        "frase": "The city itself is very small.",
        "frase_pt": "A cidade em si é muito pequena."
    },
    "century": {
        "frase": "This house was built in the last century.",
        "frase_pt": "Esta casa foi construída no século passado."
    },
    "usually": {
        "frase": "I usually drink tea in the morning.",
        "frase_pt": "Eu geralmente tomo chá de manhã."
    },
    "thus": {
        "frase": "He worked hard and thus won the game.",
        "frase_pt": "Ele trabalhou duro e deste modo ganhou o jogo."
    },
    "fund": {
        "frase": "They started a fund to help people.",
        "frase_pt": "Eles iniciaram um fundo para ajudar pessoas."
    },
    "environmental": {
        "frase": "We must study these environmental questions.",
        "frase_pt": "Nós devemos estudar essas questões ambientais."
    },
    "pm": {
        "frase": "The train was here at five pm.",
        "frase_pt": "O trem esteve aqui às cinco da tarde."
    },
    "democrat": {
        "frase": "He has been a Democrat for twenty years.",
        "frase_pt": "Ele é um democrata há vinte anos."
    },
    "management": {
        "frase": "Good management is important for business.",
        "frase_pt": "Uma boa gestão é importante para os negócios."
    },
    "onto": {
        "frase": "He walked onto the ground.",
        "frase_pt": "Ele caminhou sobre o chão.",
        "def_en": "to a position on or upon",
        "def_pt": "para uma posição sobre ou em direção a"
    },
    "perform": {
        "frase": "She will perform a new song tonight.",
        "frase_pt": "Ela vai apresentar uma nova música hoje à noite."
    },
    "instead": {
        "frase": "Can I have water instead of tea?",
        "frase_pt": "Posso beber água em vez de chá?"
    },
    "tend": {
        "frase": "Young people tend to ask questions.",
        "frase_pt": "Pessoas jovens tendem a fazer perguntas."
    },
    "report": {
        "frase": "I will report the facts to you.",
        "frase_pt": "Eu vou relatar os fatos para você."
    },
    "along": {
        "frase": "We walked along the street.",
        "frase_pt": "Nós caminhamos ao longo da rua."
    },
    "late": {
        "frase": "He was late for class.",
        "frase_pt": "Ele estava atrasado para a aula."
    },
    "care": {
        "frase": "She has no care for money.",
        "frase_pt": "Ela não se importa com dinheiro."
    },
    "raise": {
        "frase": "You can raise your hand.",
        "frase_pt": "Você pode levantar a sua mão."
    },
    "appear": {
        "frase": "He did not appear at the meeting.",
        "frase_pt": "Ele não apareceu na reunião."
    },
    "research": {
        "frase": "The school does research on energy.",
        "frase_pt": "A escola faz pesquisas sobre energia."
    },
    "project": {
        "frase": "We project big growth next year.",
        "frase_pt": "Nós projetamos um grande crescimento no próximo ano."
    },
    "resume": {
        "frase": "We will resume our work next week.",
        "frase_pt": "Nós vamos retomar nosso trabalho na próxima semana."
    },
    "produce": {
        "frase": "They sell green produce at the store.",
        "frase_pt": "Eles vendem produtos agrícolas verdes na loja."
    },
    "tender": {
        "frase": "The baby has tender skin.",
        "frase_pt": "O bebê tem a pele tenra e macia."
    },
    "leave": {
        "frase": "He had three days of paid leave.",
        "frase_pt": "Ele teve três dias de licença remunerada."
    },
    "sound": {
        "frase": "She has a sound body and mind.",
        "frase_pt": "Ela tem um corpo e uma mente sãos."
    },
    "second": {
        "frase": "Who will second this idea?",
        "frase_pt": "Quem vai apoiar esta ideia?"
    },
    "tip": {
        "frase": "I gave a small tip for the service.",
        "frase_pt": "Eu dei uma pequena gorjeta pelo serviço."
    },
    "season": {
        "frase": "You can season the food well.",
        "frase_pt": "Você pode temperar bem a comida."
    },
    "flat": {
        "frase": "The land is very flat and green.",
        "frase_pt": "A terra é muito plana e verde."
    },
    "spot": {
        "frase": "I could spot him in the room.",
        "frase_pt": "Eu consegui avistá-lo na sala."
    },
    "figure": {
        "frase": "I figure that he is at home.",
        "frase_pt": "Eu calculo/imagino que ele esteja em casa."
    },
    "treat": {
        "frase": "I will treat you to a drink.",
        "frase_pt": "Eu vou te pagar uma bebida."
    },
    "draw": {
        "frase": "The game will draw many people.",
        "frase_pt": "O jogo vai atrair muitas pessoas."
    },
    "issue": {
        "frase": "They will issue a new card for you.",
        "frase_pt": "Eles vão emitir um novo cartão para você."
    },
    "charge": {
        "frase": "They will charge him with the crime.",
        "frase_pt": "Eles vão acusá-lo pelo crime."
    },
    "unearth": {
        "frase": "They want to unearth the secret.",
        "frase_pt": "Eles querem desenterrar o segredo."
    },
    "flaky": {
        "frase": "His friend was very flaky today.",
        "frase_pt": "O amigo dele estava muito inconsistente/esquisito hoje."
    },
    "agm": {
        "frase": "All important members will be at the AGM.",
        "frase_pt": "Todos os membros importantes estarão na AGM."
    },
    "nor": {
        "frase": "It is neither good nor bad.",
        "frase_pt": "Não é nem bom nem ruim.",
        "def_en": "used after 'neither' to introduce the second of two negative alternatives",
        "def_pt": "usado após 'neither' para introduzir a segunda alternativa negativa"
    },
    "citizen": {
        "frase": "He is a citizen of this country.",
        "frase_pt": "Ele é um cidadão deste país.",
        "def_en": "a person who legally belongs to a country",
        "def_pt": "uma pessoa que pertence legalmente a um país"
    },
    "income": {
        "frase": "He has a good income from his work.",
        "frase_pt": "Ele tem uma boa renda do seu trabalho.",
        "def_en": "money that is earned from work or investments",
        "def_pt": "dinheiro que é ganho do trabalho ou investimentos"
    },
    "board": {
        "frase": "It is time to board the plane.",
        "frase_pt": "É hora de embarcar no avião.",
        "def_en": "to get into a plane, train, or ship (embarcar em veículo/avião)",
        "def_pt": "entrar em avião, trem ou navio (embarcar em veículo/avião)"
    },
    "throw": {
        "frase": "Can you throw the ball to me?",
        "frase_pt": "Você pode jogar a bola para mim?",
        "def_en": "to cause something to move through the air by moving your arm quickly",
        "def_pt": "jogar ou arremessar algo com a mão pelo ar"
    },
    "spring": {
        "frase": "He made a quick spring from the chair.",
        "frase_pt": "Ele deu um salto rápido da cadeira."
    },
    "challenge": {
        "frase": "Learning a new language is a big challenge.",
        "frase_pt": "Aprender um novo idioma é um grande desafio."
    },
    "instead": {
        "frase": "He stayed home instead of going out.",
        "frase_pt": "Ele ficou em casa em vez de sair."
    },
    "western": {
        "frase": "They live in the western part of the city.",
        "frase_pt": "Eles moram na parte ocidental da cidade."
    },
    "argument": {
        "frase": "That is a very strong argument for the plan.",
        "frase_pt": "Esse é um argumento muito forte a favor do plano."
    },
    "unless": {
        "frase": "You cannot go in unless you ask me first.",
        "frase_pt": "Você não pode entrar a menos que me peça primeiro."
    },
    "worth": {
        "frase": "This old book is worth a lot of money.",
        "frase_pt": "Este livro antigo vale muito dinheiro."
    },
    "procedure": {
        "frase": "You must follow the normal procedure at work.",
        "frase_pt": "Você deve seguir o procedimento normal no trabalho."
    },
    "slightly": {
        "frase": "This room is slightly different from that one.",
        "frase_pt": "Este quarto é ligeiramente diferente daquele."
    },
    "committee": {
        "frase": "The committee will meet again next week.",
        "frase_pt": "O comitê se reunirá novamente na próxima semana."
    },
    "eastern": {
        "frase": "She comes from the eastern part of the country.",
        "frase_pt": "Ela vem da parte oriental do país."
    },
    "civic": {
        "frase": "It is a very important civic group in the city.",
        "frase_pt": "É um grupo cívico muito importante na cidade."
    },
    "magnitude": {
        "frase": "We did not know the full magnitude of the problem.",
        "frase_pt": "Não sabíamos a magnitude total do problema."
    },
    "hostage": {
        "frase": "The man was held as a hostage for two days.",
        "frase_pt": "O homem foi mantido como refém por dois dias."
    }
}

def find_ready_sentence_and_def(termo):
    t_raw = (termo or "").strip()
    t_lower = t_raw.lower()
    t_clean = re.sub(r'\(.*?\)', '', t_lower).strip()

    known_set, unknown_set = get_user_vocab_profile()

    # 0. Checar frases curadas de estrita conformidade i+1
    curated = CURATED_I1_SENTENCES.get(t_clean) or CURATED_I1_SENTENCES.get(t_lower)
    if curated:
        frase = curated["frase"]
        frase_pt = curated["frase_pt"]
        mwld_matches = MWLD_BY_WORD.get(t_clean, []) or MWLD_BY_WORD.get(t_lower, [])
        def_en = curated.get("def_en", "")
        def_pt = curated.get("def_pt", "")
        ipa = ""
        audio_url = ""
        if (not def_en) and mwld_matches:
            cand_m = mwld_matches[0]
            def_en = cand_m.get("definition_en", "")
            ipa = cand_m.get("ipa", "")
            audio_url = cand_m.get("audio_url", "")
        elif mwld_matches:
            ipa = mwld_matches[0].get("ipa", "")
            audio_url = mwld_matches[0].get("audio_url", "")
        if def_en and not def_pt:
            def_pt = translate_to_pt_sync(def_en)
        return {
            "frase": frase,
            "frase_pt": frase_pt,
            "def_en": def_en,
            "def_pt": def_pt,
            "ipa": ipa,
            "audio_url": audio_url,
            "mairo_audio": "",
            "source": "Curadoria i+1 Estrita",
            "is_strict_i1": True,
            "extra_unknowns": []
        }

    cands = get_term_candidates(termo)
    pool = []

    # 1. Candidatos do Mairo Vergara por palavra-chave (projetadas para este termo)
    for c in cands:
        for item in MAIRO_SENTENCES_BY_KEYWORD.get(c, []):
            if item.get("en"):
                pool.append({
                    "en": item["en"],
                    "pt": item.get("pt", ""),
                    "audio": item.get("audio", ""),
                    "source": "Mairo Vergara",
                    "priority": 1
                })

    # 2. Candidatos do dicionário MWLD
    for c in cands:
        for ac in MWLD_BY_WORD.get(c, []):
            for ex in [ac.get("example_1"), ac.get("example_2")]:
                if ex and len(ex.split()) >= 3:
                    pool.append({
                        "en": ex,
                        "pt": "",
                        "audio": "",
                        "source": "Dicionário MWLD",
                        "priority": 2
                    })

    # 3. Candidatos do Mairo Vergara por ocorrência de palavra
    for c in cands:
        for item in MAIRO_SENTENCES_BY_WORD.get(c, []):
            if item.get("en"):
                pool.append({
                    "en": item["en"],
                    "pt": item.get("pt", ""),
                    "audio": item.get("audio", ""),
                    "source": "Mairo Vergara (Contexto)",
                    "priority": 3
                })

    # Avaliar e pontuar candidatos com algoritmo i+1
    scored = []
    for cand in pool:
        u_cnt, unks, is_strict = evaluate_sentence_i1(cand["en"], termo, known_set, unknown_set)
        tokens = re.findall(r"\b[a-zA-Z]+\b", cand["en"])
        length_penalty = 0.1 * max(0, len(tokens) - 14) + (0.5 if len(tokens) < 4 else 0.0)
        has_audio = 1.0 if cand.get("audio") else 0.0
        score = (u_cnt * 100) + (cand["priority"] * 10) + length_penalty - (2.0 * has_audio)
        scored.append((score, u_cnt, unks, is_strict, cand))

    scored.sort(key=lambda x: x[0])

    mwld_cand = None
    for cand_key in cands:
        matches = MWLD_BY_WORD.get(cand_key, [])
        if matches:
            mwld_cand = matches[0]
            break

    def_en = ""
    def_pt = ""
    ipa = ""
    audio_url = ""
    if mwld_cand:
        d = mwld_cand.get("definition_en", "")
        if is_valid_definition(d):
            def_en = d
        ipa = mwld_cand.get("ipa", "")
        audio_url = mwld_cand.get("audio_url", "")

    if scored and scored[0][1] == 0:
        # Quando há múltiplas opções em conformidade estrita i+1, Jev seleciona a pedagogicamente ideal
        zero_unknown_cands = [x[4] for x in scored if x[1] == 0]
        if len(zero_unknown_cands) > 1:
            c = curate_best_sentence_with_jev(termo, zero_unknown_cands, def_en)
        else:
            c = scored[0][4]

        frase = c["en"]
        frase_pt = c.get("pt", "")
        mairo_audio = c.get("audio", "")
        source = c.get("source", "Acervo")
        if frase and not frase_pt:
            frase_pt = translate_to_pt_sync(re.sub(r'<[^>]+>', '', frase))
        if def_en and not def_pt:
            def_pt = translate_to_pt_sync(def_en)
        return {
            "frase": frase,
            "frase_pt": frase_pt,
            "def_en": def_en,
            "def_pt": def_pt,
            "ipa": ipa,
            "audio_url": audio_url,
            "mairo_audio": mairo_audio,
            "source": source,
            "is_strict_i1": True,
            "extra_unknowns": []
        }

    # Se não houver candidato com 0 palavras desconhecidas, ranqueia os melhores com Jev
    best_cand = scored[0] if scored else None
    if scored and len(scored) > 1:
        top_pool = [x[4] for x in scored[:3]]
        cand_dict = curate_best_sentence_with_jev(termo, top_pool, def_en)
        extra_unknowns = best_cand[2] if best_cand else []
    else:
        cand_dict = best_cand[4] if best_cand else {}
        extra_unknowns = best_cand[2] if best_cand else []

    frase = cand_dict.get("en", "")
    frase_pt = cand_dict.get("pt", "")
    mairo_audio = cand_dict.get("audio", "")
    source = cand_dict.get("source", "Acervo")

    if frase and not frase_pt:
        frase_pt = translate_to_pt_sync(re.sub(r'<[^>]+>', '', frase))
    if def_en and not def_pt:
        def_pt = translate_to_pt_sync(def_en)

    return {
        "frase": frase,
        "frase_pt": frase_pt,
        "def_en": def_en,
        "def_pt": def_pt,
        "ipa": ipa,
        "audio_url": audio_url,
        "mairo_audio": mairo_audio,
        "source": source,
        "is_strict_i1": (best_cand[1] == 0) if best_cand else False,
        "extra_unknowns": extra_unknowns
    }

SUBDECK_PRIORITY = {
    "01k": 1, "pv-top150": 2, "02k": 3, "03k": 4, "collocations": 5, "pv-all": 6,
    "04k": 7, "idioms": 8, "05k": 9, "06k": 10, "07k": 11, "08k": 12, "09k": 13, "10k": 14,
    "12k": 15, "14k": 16, "16k": 17, "18k": 18, "20k": 20,
    "25k": 25, "30k": 30, "40k": 40, "50k": 50, "60k": 60
}

def get_term_importance(termo):
    """
    Calcula a importância lexical de um termo com base na frequência real da língua inglesa:
    - Decks de maior frequência (01k = Top 1.000) têm prioridade 1 (máxima).
    - Dentro do mesmo subdeck, respeita o índice de ocorrência/frequência na lista MWLD.
    - Termos fora do MWLD recebem prioridade 99.
    Retorna: (subdeck_prio, frequency_idx, subdeck_name)
    """
    t_clean = (termo or "").strip().lower()
    matches = MWLD_BY_WORD.get(t_clean, [])
    if not matches:
        t_sub = re.sub(r'\(.*?\)', '', t_clean).strip()
        matches = MWLD_BY_WORD.get(t_sub, [])

    if matches:
        m = matches[0]
        s = m.get("subdeck", "01k")
        prio = SUBDECK_PRIORITY.get(s, 50)
        idx = 999999
        m_id = m.get("id", "")
        parts = m_id.split("_")
        if parts and parts[-1].isdigit():
            idx = int(parts[-1])
        return (prio, idx, s)

    return (99, 999999, "Geral")

NOISE_WORDS = {
    # Stopwords & contrações
    'the', 'a', 'an', 'and', 'or', 'but', 'of', 'to', 'in', 'on', 'at', 'for', 
    'with', 'by', 'from', 'as', 'into', 'he', 'she', 'it', 'they', 'we', 'i', 
    'you', 'me', 'him', 'her', 'them', 'us', 'my', 'your', 'his', 'their', 'our', 
    'its', 'be', 'am', 'is', 'are', 'was', 'were', 'been', 'being',
    "can't", "don't", "won't", "didn't", "it's", "you're", "they're", "we're", "i'm", "i've", "i'll", "that's", "what's", "there's",
    # Países, nacionalidades, dias e meses
    'american', 'british', 'french', 'spanish', 'german', 'chinese', 'japanese', 'italian', 'russian',
    'america', 'britain', 'england', 'france', 'london', 'paris',
    'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday',
    'january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september', 'october', 'november', 'december',
    # Números ordinais e cardinais básicos
    'zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten',
    'eleven', 'twelve', 'thirteen', 'fourteen', 'fifteen', 'sixteen', 'seventeen', 'eighteen', 'nineteen',
    'twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy', 'eighty', 'ninety', 'hundred', 'thousand', 'million',
    'first', 'third', 'fourth', 'fifth', 'sixth', 'seventh', 'eighth', 'ninth', 'tenth'
}

FALSE_COGNATES = {
    "pretend": "Falso Amigo! Significa 'FINGIR' (não pretender). Pretender = intend.",
    "intend": "Significa 'PRETENDER / TER INTENÇÃO' (não entender). Entender = understand.",
    "actually": "Falso Amigo! Significa 'NA VERDADE / REALMENTE' (não atualmente). Atualmente = currently.",
    "currently": "Significa 'ATUALMENTE' (não correntemente).",
    "push": "Falso Amigo! Significa 'EMPURRAR' (não puxar). Puxar = pull.",
    "pull": "Significa 'PUXAR' (não pular). Pular = jump.",
    "realize": "Significa 'DAR-SE CONTA / PERCEBER', além de concretizar algo.",
    "notice": "Significa 'NOTAR / REPARAR' (não notícia). Notícia = news.",
    "novel": "Como substantivo é 'ROMANCE (LIVRO)', e adjetivo é 'INÉDITO / INOVADOR' (não novela). Novela = soap opera.",
    "fabric": "Falso Amigo! Significa 'TECIDO' (não fábrica). Fábrica = factory.",
    "factory": "Significa 'FÁBRICA'.",
    "eventually": "Falso Amigo! Significa 'NO FINAL DAS CONTAS / COM O TEMPO' (não eventualmente). Às vezes = occasionally.",
    "sensible": "Falso Amigo! Significa 'SENSATO / PRUDENTE' (não sensível). Sensível = sensitive.",
    "sensitive": "Significa 'SENSÍVEL / DELICADO'.",
    "sympathetic": "Falso Amigo! Significa 'COMPREENSIVO / SOLIDÁRIO' (não simpático). Simpático = nice/friendly.",
    "prejudice": "Falso Amigo! Significa 'PRECONCEITO' (não prejuízo). Prejuízo = loss/damage.",
    "comprehensive": "Falso Amigo! Significa 'ABRANGENTE / COMPLETO' (não compreensivo). Compreensivo = sympathetic.",
    "exquisite": "Falso Amigo! Significa 'REFINADO / EXCEPCIONAL' (não esquisito). Esquisito = strange/weird.",
    "costume": "Falso Amigo! Significa 'FANTASIA / TRAJE TÍPICO' (não costume cotidiano). Hábito = habit/custom.",
    "parents": "Falso Amigo! Significa 'PAIS (PAI E MÃE)' (não parentes). Parentes = relatives.",
    "relatives": "Significa 'PARENTES'.",
    "anthem": "Falso Amigo! Significa 'HINO' (não antena). Antena = antenna.",
    "injury": "Falso Amigo! Significa 'FERIMENTO / LESÃO' (não injúria verbal). Insulto = insult.",
    "collar": "Falso Amigo! Significa 'GOLA / COLEIRA' (não colar). Colar de joia = necklace.",
    "balcony": "Falso Amigo! Significa 'SACADA / VARANDA' (não balcão). Balcão = counter.",
    "attend": "Falso Amigo! Significa 'COMPARECER / FREQUENTAR' (não atender telefone/cliente). Atender = answer/assist.",
    "assist": "Significa 'AJUDAR / PRESTAR SOCORRO' (não assistir TV). Assistir TV = watch.",
    "convict": "Significa 'CONDENAR / RÉU CONDENADO' (não convicto de certeza). Convicto = convinced.",
    "deception": "Falso Amigo! Significa 'ENGANO / GOLPE' (não decepção). Decepção = disappointment.",
    "disappointment": "Significa 'DECEPÇÃO / DESAPONTAMENTO'.",
    "expert": "Significa 'ESPECIALISTA / PERITO' (não esperto). Esperto = smart/clever.",
    "legend": "Falso Amigo! Significa 'LENDA' (não legenda de filme). Legenda = subtitle.",
    "subtitle": "Significa 'LEGENDA'.",
    "mayor": "Falso Amigo! Significa 'PREFEITO' (não maior). Maior = bigger/greater.",
    "physician": "Falso Amigo! Significa 'MÉDICO CLÍNICO' (não físico). Físico = physicist.",
    "resume": "Significa 'RETOMAR / REINICIAR' ou 'CURRÍCULO' (não resumo). Resumo = summary.",
    "summary": "Significa 'RESUMO / SÍNTESE'.",
    "idiom": "Significa 'EXPRESSÃO IDIOMÁTICA' (não língua/idioma). Língua = language.",
    "apology": "Significa 'PEDIDO DE DESCULPAS' (não apologia/elogio público).",
    "argument": "Significa 'DISCUSSÃO / BATE-BOCA', além de argumento lógico.",
    "cafeteria": "Significa 'REFEITÓRIO / CANTINA' (não cafeteria comum). Cafeteria = coffee shop.",
    "cigar": "Significa 'CHARUTO' (não cigarro). Cigarro = cigarette.",
    "college": "Significa 'FACULDADE / ENSINO SUPERIOR' (não colégio). Colégio = school/high school.",
    "contest": "Significa 'CONCURSO / COMPETIÇÃO' (não contexto). Contexto = context.",
    "data": "Significa 'DADOS / INFORMAÇÕES' (não data de calendário). Data de calendário = date.",
    "estate": "Significa 'PATRIMÔNIO / PROPRIEDADE / BENS' (não estado geográfico). Estado = state.",
    "exit": "Significa 'SAÍDA' (não êxito/sucesso). Êxito = success.",
    "journal": "Significa 'REVISTA CIENTÍFICA / DIÁRIO' (não jornal diário). Jornal = newspaper.",
    "pasta": "Significa 'MASSA (MACARRÃO)' (não pasta de dente ou pasta de papéis).",
    "policy": "Significa 'POLÍTICA/DIRETRIZ DE EMPRESA/ESTADO' ou 'APÓLICE' (não polícia). Polícia = police.",
    "tax": "Significa 'IMPOSTO / TRIBUTO' (não taxa de juros ou táxi). Taxa = rate; Táxi = taxi.",
    "compromise": "Falso Amigo! Significa 'ACORDO / CONCESSÃO / ENTRAR EM ACORDO' (não compromisso de agenda). Compromisso = appointment / commitment.",
    "custom": "Significa 'HÁBITO / COSTUME' ou 'ALFÂNDEGA' (não fantasia). Fantasia = costume.",
    "devolution": "Significa 'DESCENTRALIZAÇÃO / TRANSFERÊNCIA DE PODER' (não devolução). Devolução = return / refund.",
    "envy": "Significa 'INVEJA / TER INVEJA' (não envio). Envio = sending / shipment.",
    "genial": "Significa 'AFÁVEL / CORDIAL / SIMPÁTICO' (não genial/gênio). Genial = brilliant / genius.",
    "hazard": "Falso Amigo! Significa 'PERIGO / RISCO / AMEAÇA' (não azar). Azar = bad luck.",
    "ingenious": "Significa 'ENGENHOSO / CRIATIVO' (não ingênuo). Ingênuo = naive.",
    "intoxicated": "Falso Amigo! Significa 'EMBRIAGADO / ALCOOLIZADO' (não intoxicação alimentar). Intoxicação = food poisoning.",
    "lecture": "Falso Amigo! Significa 'PALESTRA / AULA MAGNA' (não leitura). Leitura = reading.",
    "library": "Falso Amigo! Significa 'BIBLIOTECA' (não livraria). Livraria = bookstore.",
    "lunch": "Falso Amigo! Significa 'ALMOÇO' (não lanche). Lanche = snack.",
    "magazine": "Falso Amigo! Significa 'REVISTA' (não magazine/loja de departamento). Loja = department store.",
    "moist": "Significa 'ÚMIDO / SUAVE' (não murcho). Murcho = withered.",
    "particular": "Significa 'ESPECÍFICO / EXIGENTE / DETALHISTA' (não privado). Privado/Particular = private.",
    "procure": "Falso Amigo! Significa 'CONSEGUIR / OBTER / ADQUIRIR' (não procurar). Procurar = look for / search.",
    "remedy": "Significa 'SOLUÇÃO / REPARAÇÃO' ou 'REMÉDIO' (remédio comum = medicine / drug).",
    "stranger": "Falso Amigo! Significa 'DESCONHECIDO / ESTRANHO (PESSOA)' (não esquisito). Estranho = weird / strange.",
    "ultimate": "Significa 'DEFINITIVO / SUPREMO / FINAL' (não último de uma fila). Último = last.",
    "silicon": "Significa 'SILÍCIO (ELEMENTO QUÍMICO)' (não silicone). Silicone = silicone.",
    "traffic": "Significa 'TRÂNSITO / TRÁFEGO DE VEÍCULOS' (não tráfico de drogas). Tráfico ilícito = trafficking."
}

CEFR_INFO = {
    "01k": {"code": "A1/A2", "label": "Iniciante / Fundamentos", "desc": "Top 1.000 termos essenciais da língua"},
    "02k": {"code": "A2", "label": "Básico Consolidado", "desc": "Top 2.000 vocabulário de sobrevivência diária"},
    "03k": {"code": "B1", "label": "Intermediário Operacional", "desc": "Top 3.000 conversação independente e trabalho"},
    "04k": {"code": "B1+", "label": "Intermediário Médio", "desc": "Top 4.000 expressividade e nuances cotidianas"},
    "05k": {"code": "B2", "label": "Intermediário Superior", "desc": "Top 5.000 vocabulário corporativo e argumentativo"},
    "06k": {"code": "B2+", "label": "Avançado Operacional", "desc": "Top 6.000 fluência espontânea em temas complexos"},
    "07k": {"code": "C1", "label": "Avançado Culto", "desc": "Top 7.000 vocabulário formal e literário"},
    "08k": {"code": "C1", "label": "Domínio Formal", "desc": "Top 8.000 precisão cirúrgica de vocabulário"},
    "09k": {"code": "C1+", "label": "Acadêmico & Técnico", "desc": "Top 9.000 textos densos e especializados"},
    "10k": {"code": "C1/C2", "label": "Quase Nativo", "desc": "Top 10.000 riqueza vocabular de nível nativo"},
    "pv-top150": {"code": "A2-B2", "label": "Top 150 Phrasal Verbs", "desc": "Os verbos frasais mais usados no inglês falado", "track": "structures"},
    "pv-all": {"code": "B1-C2", "label": "Phrasal Verbs (Acervo Completo)", "desc": "Mais de 5.300 phrasal verbs com exemplos e tradução", "track": "structures"},
    "collocations": {"code": "B1-C1", "label": "Collocations Oxford", "desc": "Combinações e colocações naturais do inglês", "track": "structures"},
    "idioms": {"code": "B2-C2", "label": "Idioms & Expressões Cotidianas", "desc": "Expressões idiomáticas nativas em contexto", "track": "structures"}
}

THEME_KEYWORDS = [
    ("💼 Negócios & Trabalho", {"business", "company", "market", "job", "office", "work", "boss", "manager", "meeting", "money", "cost", "price", "pay", "profit", "contract", "trade", "deal", "economy", "finance", "client", "customer", "firm", "corporate", "career", "salary", "industry", "sell", "buy", "hire", "fired", "interview", "report", "project"}),
    ("💻 Tecnologia & Inovação", {"computer", "software", "phone", "system", "app", "digital", "internet", "code", "device", "data", "screen", "machine", "robot", "online", "network", "technology", "tech", "electronic", "server", "web", "program", "file", "download"}),
    ("🗣️ Cotidiano & Convivência", {"home", "house", "room", "family", "friend", "dinner", "breakfast", "lunch", "food", "eat", "drink", "kitchen", "morning", "night", "weekend", "bed", "sleep", "street", "car", "bus", "train", "clean", "cook", "wear", "clothes", "coffee", "tea", "restaurant", "store", "shop"}),
    ("🧠 Emoção & Comportamento", {"feel", "feeling", "emotion", "mind", "happy", "sad", "angry", "fear", "scared", "hope", "dream", "thought", "think", "attitude", "behavior", "habit", "worry", "calm", "love", "hate", "trust", "courage", "confidence", "psychology", "mental", "mood"}),
    ("🎓 Educação & Aprendizado", {"school", "study", "student", "teacher", "class", "book", "learn", "lesson", "college", "university", "test", "exam", "grade", "read", "write", "paper", "homework", "library", "course", "knowledge", "degree"}),
    ("🩺 Saúde & Bem-estar", {"health", "doctor", "hospital", "medicine", "pain", "sick", "ill", "body", "exercise", "workout", "fitness", "sleep", "diet", "disease", "treatment", "cure", "drug", "care", "injury", "blood", "headache"}),
    ("⚖️ Sociedade, Lei & Justiça", {"law", "rule", "police", "court", "judge", "crime", "legal", "government", "president", "vote", "rights", "citizen", "tax", "society", "public", "state", "policy", "justice", "prison", "suspect"}),
    ("🎨 Cultura, Arte & Lazer", {"music", "art", "song", "movie", "film", "game", "sport", "play", "dance", "theatre", "leisure", "hobby", "concert", "draw", "paint", "guitar", "piano", "festival"}),
    ("✈️ Viagem & Lugares", {"travel", "trip", "flight", "plane", "hotel", "airport", "vacation", "holiday", "visit", "country", "city", "beach", "mountain", "tour", "ticket", "luggage", "passport", "world"})
]

def detect_sentence_theme(sentence, word=""):
    text = (sentence + " " + word).lower()
    words_set = set(re.findall(r'[a-z]+', text))
    for theme_label, kws in THEME_KEYWORDS:
        if words_set.intersection(kws):
            return theme_label
    return "🌐 Conversação & Geral"

def get_user_cefr_status():
    total_known = 0
    total_gaps = 0
    total_doubt = 0
    for t_data in KNOWLEDGE_MAP.get("mapa_vocabulario", {}).values():
        st = t_data.get("status_geral")
        if st == "conhecido":
            total_known += 1
        elif st == "desconhecido":
            total_gaps += 1
        elif st == "duvida":
            total_doubt += 1
        for ac in t_data.get("acepcoes", []):
            ast = ac.get("status")
            if ast == "conhecido":
                total_known += 1
            elif ast == "desconhecido":
                total_gaps += 1
            elif ast == "duvida":
                total_doubt += 1

    if total_known < 600:
        lvl = {"code": "A1/A2", "label": "Básico em Formação", "desc": "Construindo alicerce dos 1.000 termos essenciais"}
    elif total_known < 1500:
        lvl = {"code": "A2+", "label": "Básico Consolidado", "desc": "Autonomia em situações rotineiras"}
    elif total_known < 3000:
        lvl = {"code": "B1", "label": "Intermediário Independente", "desc": "Conversação e leitura autônoma"}
    elif total_known < 5000:
        lvl = {"code": "B2", "label": "Intermediário Superior", "desc": "Fluência em trabalho e temas abstratos"}
    else:
        lvl = {"code": "C1", "label": "Avançado Fluente", "desc": "Domínio refinado e vocabulário espontâneo"}
    
    lvl["known_count"] = total_known
    lvl["gaps_count"] = total_gaps
    lvl["doubt_count"] = total_doubt
    return lvl

COUNT_SETTINGS_FILE = (
    os.path.join(PERSISTENT_DATA_DIR, "lexis_settings.json") if PERSISTENT_DATA_DIR
    else os.path.join(WORKSPACE_DIR, "lexis_settings.json")
)
COUNT_SETTINGS = {
    "count_mode": lc.DEFAULT_MODE,
    "family_level": lc.DEFAULT_FAMILY_LEVEL,
    "family_splits": [],
}
COUNT_LOCK = threading.RLock()
_COUNT_RESOLVERS = {}
_COUNT_INDEXES = {}
WORD_BANDS = ["%02dk" % i for i in range(1, 21)]


def load_count_settings():
    try:
        if os.path.exists(COUNT_SETTINGS_FILE):
            with open(COUNT_SETTINGS_FILE, "r", encoding="utf-8-sig") as f:
                raw_cfg = json.load(f)
            if isinstance(raw_cfg, dict):
                with COUNT_LOCK:
                    COUNT_SETTINGS["count_mode"] = lc.normalize_mode(raw_cfg.get("count_mode"))
                    COUNT_SETTINGS["family_level"] = lc.normalize_family_level(raw_cfg.get("family_level"))
                    splits = raw_cfg.get("family_splits")
                    COUNT_SETTINGS["family_splits"] = sorted({
                        re.sub(r"[^a-z]", "", str(x).lower()) for x in (splits if isinstance(splits, list) else [])
                    } - {""})
    except Exception as e:
        print(f"Aviso ao carregar configuracoes de contagem: {e}")


def save_count_settings():
    with COUNT_LOCK:
        payload = dict(COUNT_SETTINGS)
    _atomic_write_json(COUNT_SETTINGS_FILE, payload, indent=2)


def count_settings_payload():
    with COUNT_LOCK:
        mode = COUNT_SETTINGS["count_mode"]
        level = COUNT_SETTINGS["family_level"]
        splits = list(COUNT_SETTINGS["family_splits"])
    return {
        "mode": mode,
        "meta": lc.mode_meta(mode),
        "family_level": level,
        "family_splits": splits,
        "modes": [{"id": k, **v} for k, v in lc.MODES.items()],
        "family_levels": [{"level": k, "label": v} for k, v in lc.FAMILY_LEVELS.items()],
    }


def _skip_for_counting(word, pos):
    if word in PURE_FUNCTION_WORDS or word.startswith("-") or word.endswith("-"):
        return True
    p = (pos or "").lower()
    return "prefix" in p or "suffix" in p or "combining form" in p


def get_unit_resolver():
    with COUNT_LOCK:
        key = (
            COUNT_SETTINGS["family_level"],
            tuple(COUNT_SETTINGS["family_splits"]),
            len(MWLD_ENTRIES),
        )
        resolver = _COUNT_RESOLVERS.get(key)
        if resolver is None:
            _COUNT_RESOLVERS.clear()
            _COUNT_INDEXES.clear()
            words, rank, wpos = set(), {}, {}
            for i, band in enumerate(WORD_BANDS, start=1):
                for e in MWLD_BY_SUBDECK.get(band, []):
                    w = (e.get("word") or "").lower().strip()
                    pos = e.get("pos", "")
                    if not w or _skip_for_counting(w, pos):
                        continue
                    words.add(w)
                    rank.setdefault(w, i)
                    wpos.setdefault(w, set()).add(lc.normalize_pos(pos))
            resolver = lc.UnitResolver(
                words, rank, COUNT_SETTINGS["family_level"], COUNT_SETTINGS["family_splits"], wpos
            )
            _COUNT_RESOLVERS[key] = resolver
    return key, resolver


def get_unit_index(mode):
    mode = lc.normalize_mode(mode)
    key, resolver = get_unit_resolver()
    with COUNT_LOCK:
        idx = _COUNT_INDEXES.get((key, mode))
        if idx is None:
            bands = [(b, MWLD_BY_SUBDECK[b]) for b in WORD_BANDS if MWLD_BY_SUBDECK.get(b)]
            idx = lc.build_unit_index(bands, mode, resolver, _skip_for_counting)
            _COUNT_INDEXES[(key, mode)] = idx
    return idx, resolver


def get_deck_progress(subdeck="01k"):
    vocab_map = KNOWLEDGE_MAP.get("mapa_vocabulario", {})
    if subdeck == "all":
        entries = MWLD_ENTRIES
        stats_subdeck = "Global"
        cefr_data = {"code": "Global", "label": "Banco Completo", "desc": "Todas as 66.000 notas"}
    else:
        entries = MWLD_BY_SUBDECK.get(subdeck, [])
        stats_subdeck = subdeck
        cefr_data = CEFR_INFO.get(subdeck, {"code": "B1", "label": "Intermediário", "desc": ""})

    count_mode = COUNT_SETTINGS.get("count_mode", lc.DEFAULT_MODE)
    if subdeck in WORD_BANDS and MWLD_BY_SUBDECK.get(subdeck):
        unit_idx, _resolver = get_unit_index(count_mode)
        cnt = lc.count_band(unit_idx, subdeck, vocab_map)
        total_u = cnt["total"]
        evaluated_u = cnt["known"] + cnt["in_study"] + cnt["doubts"] + cnt["gaps"]
        return {
            "subdeck": stats_subdeck,
            "total": total_u,
            "evaluated": evaluated_u,
            "remaining": max(0, total_u - evaluated_u),
            "percent": int((evaluated_u / total_u * 100) if total_u > 0 else 0),
            "cefr": cefr_data,
            "user_level": get_user_cefr_status(),
            "count_mode": count_mode,
            "unit_label": lc.MODES[count_mode]["unit_plural"],
        }

    seen_words = set()
    evaluated_words = set()

    for e in entries:
        w_lower = e["word"].lower().strip()
        if w_lower in PURE_FUNCTION_WORDS or w_lower.startswith("-") or w_lower.endswith("-"):
            continue
        pos_lower = e.get("pos", "").lower()
        if "prefix" in pos_lower or "suffix" in pos_lower or "combining form" in pos_lower:
            continue

        if w_lower not in seen_words:
            seen_words.add(w_lower)
            if w_lower in vocab_map:
                t_data = vocab_map[w_lower]
                st = t_data.get("status_geral")
                if st in ["conhecido", "desconhecido", "duvida", "em_estudo"]:
                    evaluated_words.add(w_lower)
                else:
                    for ac in t_data.get("acepcoes", []):
                        if ac.get("status") in ["conhecido", "desconhecido", "duvida", "em_estudo"]:
                            evaluated_words.add(w_lower)
                            break

    total = len(seen_words)
    evaluated = len(evaluated_words)
    remaining = max(0, total - evaluated)
    percent = int((evaluated / total * 100) if total > 0 else 0)

    user_lvl = get_user_cefr_status()

    return {
        "subdeck": stats_subdeck,
        "total": total,
        "evaluated": evaluated,
        "remaining": remaining,
        "percent": percent,
        "cefr": cefr_data,
        "user_level": user_lvl,
        "count_mode": count_mode,
        "unit_label": "palavras",
    }

def get_all_subdecks_summary():
    """
    Avalia os subdecks em ordem crescente (01k..10k) e identifica
    o primeiro subdeck com palavras pendentes (remaining > 0) como o atual sendo estudado.
    """
    candidate_subdecks = ["01k", "02k", "03k", "04k", "05k", "06k", "07k", "08k", "09k", "10k"]
    summary = {}
    completed = []
    active = None
    for s in candidate_subdecks:
        st = get_deck_progress(s)
        rem = st.get("remaining", 0)
        pct = st.get("percent", 0)
        tot = st.get("total", 0)
        summary[s] = {"percent": pct, "remaining": rem, "total": tot}
        if rem == 0 and tot > 0:
            completed.append(s)
        elif active is None and rem > 0:
            active = s
    return active or "01k", completed, summary

IRREGULAR_VERBS = {
    'say': ['said'], 'go': ['went', 'gone'], 'see': ['saw', 'seen'],
    'make': ['made'], 'take': ['took', 'taken'], 'come': ['came'],
    'know': ['knew', 'known'], 'get': ['got', 'gotten'], 'give': ['gave', 'given'],
    'find': ['found'], 'think': ['thought'], 'tell': ['told'],
    'become': ['became'], 'leave': ['left'], 'feel': ['felt'],
    'bring': ['brought'], 'buy': ['bought'], 'teach': ['taught'],
    'write': ['wrote', 'written'], 'run': ['ran'], 'stand': ['stood'],
    'lose': ['lost'], 'pay': ['paid'], 'meet': ['met'], 'sit': ['sat'],
    'speak': ['spoke', 'spoken'], 'read': ['read'], 'hear': ['heard'],
    'fall': ['fell', 'fallen'], 'hold': ['held'], 'send': ['sent'], 'drive': ['drove', 'driven']
}

def tag_sentence_for_translation(sentence, word):
    if not sentence or not word:
        return sentence or ""
    # Se já tem <i> ou <b>, normaliza para <b>
    if re.search(r'<[bi]>[^<]+</[bi]>', sentence, re.IGNORECASE):
        return re.sub(r'<([bi])>([^<]+)</\1>', r'<b>\2</b>', sentence)
    
    # Casar palavra e flexões regulares
    pat = re.compile(rf'\b({re.escape(word)}[a-zA-Z]*)\b', re.IGNORECASE)
    if pat.search(sentence):
        return pat.sub(r'<b>\1</b>', sentence)

    # Casar irregulares
    irr = IRREGULAR_VERBS.get(word.lower(), [])
    for v in irr:
        p_irr = re.compile(rf'\b({re.escape(v)})\b', re.IGNORECASE)
        if p_irr.search(sentence):
            return p_irr.sub(r'<b>\1</b>', sentence)

    return sentence

def clean_portuguese_tag(tagged_pt, en_word):
    if not tagged_pt or ("<b" not in tagged_pt and "<i" not in tagged_pt):
        return tagged_pt
    w_lower = (en_word or "").lower().strip()
    
    # 1. Separar pronomes oblíquos da tag (ex: <b>me ajudaria</b> -> me <b>ajudaria</b>)
    clitics = r'(?:me|te|se|nos|vos|lhe|lhes|o|a|os|as)'
    if w_lower not in ['me', 'him', 'her', 'us', 'them', 'it', 'you']:
        tagged_pt = re.sub(rf'<([bi])>({clitics})\s+([^<]+)</\1>', r'\2 <\1>\3</\1>', tagged_pt, flags=re.IGNORECASE)

    # 2. Separar artigos/preposições da tag (ex: <b>um carro</b> -> um <b>carro</b>)
    articles = r'(?:o|a|os|as|um|uma|uns|umas|de|do|da|dos|das|em|no|na|nos|nas|ao|à|aos|às|por|pelo|pela|pelos|pelas)'
    if w_lower not in ['a', 'an', 'the', 'of', 'in', 'on', 'at', 'to', 'for', 'by']:
        tagged_pt = re.sub(rf'<([bi])>({articles})\s+([^<]+)</\1>', r'\2 <\1>\3</\1>', tagged_pt, flags=re.IGNORECASE)

    return tagged_pt

PURE_FUNCTION_WORDS = NOISE_WORDS

def extract_focus_word_from_fields(fields):
    """Extrai a palavra em foco de uma nota do Anki a partir dos campos Frente/Anverso ou Verso/Reverso."""
    if not isinstance(fields, dict):
        return None
    back_html = fields.get("Reverso", {}).get("value") or fields.get("Verso", {}).get("value") or ""
    m = re.search(r'<b>\s*([^/<]+?)(?:\s*/|<|\b)', back_html)
    if m:
        cand = re.sub(r'<[^>]+>', '', m.group(1)).strip().lower()
        if cand and cand not in ("en", "pt", "tema", "br", "definicao", "exemplo"):
            return cand
    front_html = fields.get("Anverso", {}).get("value") or fields.get("Frente", {}).get("value") or ""
    m_bold = re.findall(r'<b>\s*([^<]+?)\s*</b>', front_html)
    if m_bold:
        cand = m_bold[0].strip().lower()
        if cand and cand not in ("en", "pt"):
            return cand
    return None

class RequestHandler(BaseHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(200)
        self.end_headers()

    def do_HEAD(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/" or path == "/index.html":
            html_file = os.path.join(WORKSPACE_DIR, "vocab_review_app.html")
            if os.path.exists(html_file):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(os.path.getsize(html_file)))
                self.end_headers()
            else:
                self.send_response(404)
                self.end_headers()
        elif path == "/api/status":
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
        else:
            self.send_response(200)
            self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            self.serve_html()
        elif path == "/api/status":
            self.handle_api_status()
        elif path == "/api/count-mode":
            self.handle_api_count_mode_get()
        elif path == "/api/family-review":
            self.handle_api_family_review(query)
        elif path == "/api/words":
            self.handle_api_words(query)
        elif path == "/api/subdecks":
            self.handle_api_subdecks()
        elif path == "/api/gaps":
            self.handle_api_gaps()
        elif path == "/api/analytics":
            self.handle_api_analytics()
        elif path == "/api/anki-hub":
            self.handle_api_anki_hub()
        elif path == "/api/immersion-playlist":
            self.handle_api_immersion_playlist(query)
        elif path == "/api/media-decks":
            self.handle_api_media_decks()
        elif path == "/api/dev-watch":
            self.handle_api_dev_watch()
        elif path == "/api/export-knowledge-map":
            self.send_json({
                **KNOWLEDGE_MAP,
                "listening_queue": load_listening_queue(),
                "library_videos": load_library_videos(),
            })
        elif path == "/api/backup/export":
            self.handle_api_backup_export()
        elif path == "/api/youtube-transcript":
            self.handle_api_youtube_transcript(query)
        elif path == "/api/listening-queue":
            self.handle_api_listening_queue_get()
        elif path == "/api/library/videos":
            self.handle_api_library_videos_get()
        elif path == "/api/library/audios":
            self.handle_api_library_audios_get()
        elif path.startswith("/static/"):
            self.serve_static(path)
        elif path.startswith("/media/"):
            self.serve_media(path)
        elif path.startswith("/library-media/"):
            self.serve_library_media(path)
        elif path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
        else:
            self.send_response(404)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Not Found")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except (TypeError, ValueError):
            self.send_json({"success": False, "error": "Content-Length invalido"}, 400)
            return
        if length < 0:
            self.send_json({"success": False, "error": "Content-Length invalido"}, 400)
            return
        if path == "/api/library/media/upload":
            self.handle_api_library_media_upload(length)
            return
        if length > MAX_JSON_BODY_BYTES:
            self.send_json({"success": False, "error": "Corpo da requisicao excede o limite"}, 413)
            return
        if length > 0:
            try:
                body = self.rfile.read(length).decode("utf-8")
                data = json.loads(body)
            except (UnicodeDecodeError, ValueError):
                self.send_json({"success": False, "error": "JSON invalido"}, 400)
                return
            if not isinstance(data, dict):
                self.send_json({"success": False, "error": "O corpo deve ser um objeto JSON"}, 400)
                return
        else:
            data = {}

        if path == "/api/evaluate":
            self.handle_api_evaluate(data)
        elif path == "/api/count-mode":
            self.handle_api_count_mode_set(data)
        elif path == "/api/family-override":
            self.handle_api_family_override(data)
        elif path == "/api/revert-evaluate":
            self.handle_api_revert_evaluate(data)
        elif path == "/api/batch-evaluate":
            self.handle_api_batch_evaluate(data)
        elif path == "/api/mark-remaining-known":
            self.handle_api_mark_remaining_known(data)
        elif path == "/api/auto-approve-functional":
            self.handle_api_auto_approve_functional(data)
        elif path == "/api/flag-intruder":
            self.handle_api_flag_intruder(data)
        elif path == "/api/inject-anki":
            self.handle_api_inject_anki(data)
        elif path == "/api/translate":
            self.handle_api_translate(data)
        elif path == "/api/jev-analyze":
            self.handle_api_jev_analyze(data)
        elif path == "/api/auto-approve-cognates":
            self.handle_api_auto_approve_cognates(data)
        elif path == "/api/enrich-gaps":
            self.handle_api_enrich_gaps(data)
        elif path == "/api/curate-sentence":
            self.handle_api_curate_sentence(data)
        elif path == "/api/import-knowledge-map":
            self.handle_api_import_knowledge_map(data)
        elif path == "/api/sync-cloud":
            self.handle_api_sync_cloud(data)
        elif path == "/api/media-chapters":
            self.handle_api_media_chapters(data)
        elif path == "/api/media-mine":
            self.handle_api_media_mine(data)
        elif path == "/api/media-delete":
            self.handle_api_media_delete(data)
        elif path == "/api/media-progress":
            self.handle_api_media_progress(data)
        elif path == "/api/media-capture-word":
            self.handle_api_media_capture_word(data)
        elif path == "/api/listening-queue/upsert":
            self.handle_api_listening_queue_upsert(data)
        elif path == "/api/listening-queue/attempt":
            self.handle_api_listening_queue_attempt(data)
        elif path == "/api/listening-queue/status":
            self.handle_api_listening_queue_status(data)
        elif path == "/api/library/videos/save":
            self.handle_api_library_videos_save(data)
        elif path == "/api/library/videos/delete":
            self.handle_api_library_videos_delete(data)
        elif path == "/api/library/audios/segments":
            self.handle_api_library_audios_segments(data)
        elif path == "/api/library/audios/delete":
            self.handle_api_library_audios_delete(data)
        elif path == "/api/backup/import":
            self.handle_api_backup_import(data)
        elif path == "/api/listening-inject-anki":
            self.handle_api_listening_inject_anki(data)
        else:
            self.send_response(404)
            self.end_headers()

    def send_json(self, data_obj, code=200):
        res = json.dumps(data_obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(res)))
        self.end_headers()
        self.wfile.write(res)

    def serve_html(self):
        html_file = os.path.join(WORKSPACE_DIR, "vocab_review_app.html")
        if os.path.exists(html_file):
            with open(html_file, "r", encoding="utf-8") as f:
                content = f.read().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        else:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"HTML template not found")

    def serve_static(self, path):
        rel = urllib.parse.unquote(path[len("/static/"):]).lstrip("/\\")
        if not rel:
            self.send_response(404)
            self.end_headers()
            return
        static_root = os.path.realpath(STATIC_DIR)
        candidate = os.path.realpath(os.path.join(static_root, rel))
        try:
            in_root = os.path.commonpath([static_root, candidate]) == static_root
        except ValueError:
            in_root = False
        if not in_root:
            self.send_response(403)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Forbidden")
            return
        if not os.path.isfile(candidate):
            self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Not Found")
            return
        ext = os.path.splitext(candidate)[1].lower()
        mime_map = {
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
            ".json": "application/json; charset=utf-8",
            ".png": "image/png",
            ".html": "text/html; charset=utf-8",
        }
        ctype = mime_map.get(ext, "application/octet-stream")
        with open(candidate, "rb") as f:
            content = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(content)

    def handle_api_dev_watch(self):
        def _mtime(p):
            try:
                return int(os.path.getmtime(p) * 1000)
            except OSError:
                return 0
        self.send_json({
            "html": _mtime(os.path.join(WORKSPACE_DIR, "vocab_review_app.html")),
            "css": _mtime(os.path.join(STATIC_DIR, "css", "lexis.css")),
            "js": _mtime(os.path.join(STATIC_DIR, "js", "lexis.js")),
        })

    def serve_media(self, path):
        filename = urllib.parse.unquote(path[len("/media/"):])
        filename = os.path.basename(filename)
        filepath = os.path.join(ANKI_MEDIA_DIR, filename)
        if os.path.exists(filepath):
            ext = os.path.splitext(filename)[1].lower()
            ctype = "audio/mpeg" if ext == ".mp3" else ("audio/wav" if ext == ".wav" else "application/octet-stream")
            try:
                with open(filepath, "rb") as f:
                    content = f.read()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(content)
            except Exception as e:
                self.send_response(500)
                self.end_headers()
        else:
            self.send_response(404)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Media not found")

    def handle_api_status(self):
        stats = KNOWLEDGE_MAP.get("estatisticas", {})
        unlinked_gaps = 0
        ready_gaps = 0
        waiting_gaps = 0
        for data in KNOWLEDGE_MAP.get("mapa_vocabulario", {}).values():
            for ac in data.get("acepcoes", []):
                st = ac.get("status")
                if st in ("desconhecido", "duvida"):
                    termo = data.get("termo", "")
                    frase = ac.get("frase_i1") or ac.get("frase_exemplo") or ""
                    def_en = ac.get("definicao") or ""
                    has_sentence = is_valid_i1_sentence(frase, termo)
                    has_def = is_valid_definition(def_en)
                    is_ready = bool(has_sentence and has_def)

                    if ac.get("card_id") or ac.get("injetado_em"):
                        continue
                    if not is_ready:
                        waiting_gaps += 1
                    else:
                        ready_gaps += 1
                        unlinked_gaps += 1

        active_subdeck, completed_subdecks, subdecks_summary = get_all_subdecks_summary()

        self.send_json({
            "usuario": KNOWLEDGE_MAP.get("usuario", "Lucas"),
            "stats": stats,
            "unlinked_gaps": unlinked_gaps,
            "ready_gaps": ready_gaps,
            "waiting_gaps": waiting_gaps,
            "active_subdeck": active_subdeck,
            "completed_subdecks": completed_subdecks,
            "subdecks_summary": subdecks_summary,
            "total_indexed": len(MWLD_ENTRIES)
        })

    def handle_api_subdecks(self):
        mwld_subdecks = []
        structures_subdecks = []
        candidate_mwld = ["01k", "02k", "03k", "04k", "05k", "06k", "07k", "08k", "09k", "10k"]
        candidate_struct = ["pv-top150", "pv-all", "collocations", "idioms"]

        for s in candidate_mwld:
            if s in MWLD_BY_SUBDECK:
                cefr = CEFR_INFO.get(s, {"code": "B1", "label": "Intermediário", "desc": ""})
                mwld_subdecks.append({
                    "name": s,
                    "label": f"Deck {s} • Nível {cefr['code']} ({cefr['label']})",
                    "count": len(MWLD_BY_SUBDECK[s]),
                    "cefr": cefr,
                    "track": "mwld"
                })

        for s in candidate_struct:
            if s in MWLD_BY_SUBDECK:
                cefr = CEFR_INFO.get(s, {"code": "B1-C1", "label": s, "desc": ""})
                structures_subdecks.append({
                    "name": s,
                    "label": f"{cefr['label']} ({len(MWLD_BY_SUBDECK[s])})",
                    "count": len(MWLD_BY_SUBDECK[s]),
                    "cefr": cefr,
                    "track": "structures"
                })

        all_subdecks = mwld_subdecks + structures_subdecks
        self.send_json({
            "subdecks": all_subdecks,
            "mwld_subdecks": mwld_subdecks,
            "structures_subdecks": structures_subdecks
        })

    def handle_api_translate(self, data):
        text = data.get("text", "")
        word = data.get("word", "")
        if word and text:
            text = tag_sentence_for_translation(text, word)
        
        cached = TRANSLATIONS_CACHE.get(text, "")
        if cached and cached != text and ("<b" in cached or "<i" in cached or not word):
            cleaned = clean_portuguese_tag(cached, word) if word else cached
            self.send_json({"text": text, "translation": cleaned})
        else:
            pt = translate_to_pt_sync(text)
            cleaned = clean_portuguese_tag(pt, word) if word else pt
            if cleaned and cleaned != text:
                TRANSLATIONS_CACHE[text] = cleaned
            self.send_json({"text": text, "translation": cleaned})

    def handle_api_jev_analyze(self, data):
        word = data.get("word", "").strip()
        definition = data.get("definition", "").strip()
        sentence = data.get("sentence", "").strip()
        if not word:
            self.send_json({"error": "Parâmetro 'word' obrigatório"}, 400)
            return

        res = analyze_word_with_jev(word, definition, sentence)
        if res:
            self.send_json({"success": True, "analysis": res})
        else:
            self.send_json({"success": False, "message": "Não foi possível analisar com Jev (verifique API Key ou conectividade)"}, 500)

    def handle_api_curate_sentence(self, data):
        """Avalia lista de sentenças candidatas com TypeSafe Jev e seleciona a melhor para o Anki."""
        word = data.get("word", "").strip()
        definition = data.get("definition", "").strip()
        sentences = data.get("sentences", [])
        if not word or not sentences:
            self.send_json({"error": "Parâmetros 'word' e 'sentences' obrigatórios"}, 400)
            return

        best = curate_best_sentence_with_jev(word, sentences, definition)
        if best:
            self.send_json({"success": True, "best_sentence": best})
        else:
            self.send_json({"success": False, "message": "Não foi possível curar com Jev"}, 500)

    def handle_api_import_knowledge_map(self, data):
        """Mescla o mapa de vocabulário da nuvem com o banco local garantindo persistência sem deadlock."""
        global KNOWLEDGE_MAP
        new_map = data.get("mapa_vocabulario", {})
        if not new_map:
            self.send_json({"error": "Dados inválidos de mapa_vocabulario"}, 400)
            return
        with LOCK:
            target_vocab = KNOWLEDGE_MAP.setdefault("mapa_vocabulario", {})
            updated_count = merge_vocabulary_maps(target_vocab, new_map)
        save_knowledge_map_memory()
        self.send_json({
            "success": True,
            "updated": updated_count,
            "total": len(KNOWLEDGE_MAP.get("mapa_vocabulario", {})),
            "stats": KNOWLEDGE_MAP.get("estatisticas", {}),
            "message": f"{len(new_map)} termos processados ({updated_count} atualizados) com sucesso!"
        })

    def handle_api_sync_cloud(self, data):
        """Sincroniza bidirecionalmente o mapa local com o servidor Google Cloud Run."""
        cloud_url = (data.get("cloud_url") if data else None) or DEFAULT_CLOUD_URL
        cloud_url = cloud_url.rstrip("/")
        try:
            export_url = f"{cloud_url}/api/export-knowledge-map"
            req_get = urllib.request.Request(export_url, headers={"User-Agent": "LexiSync-Desktop/2.0"})
            with urllib.request.urlopen(req_get, timeout=12.0) as res_get:
                cloud_data = json.loads(res_get.read().decode("utf-8"))
            cloud_vocab = cloud_data.get("mapa_vocabulario", {})
            with LOCK:
                local_vocab = KNOWLEDGE_MAP.setdefault("mapa_vocabulario", {})
                pulled_updates = merge_vocabulary_maps(local_vocab, cloud_vocab)
            save_knowledge_map_memory()
            if isinstance(cloud_data.get("listening_queue"), list):
                for cq in cloud_data["listening_queue"]:
                    if isinstance(cq, dict):
                        upsert_listening_queue_item(cq)
            if isinstance(cloud_data.get("library_videos"), list):
                for cv in cloud_data["library_videos"]:
                    if isinstance(cv, dict):
                        upsert_library_video(cv)

            # Enviar deltas locais de volta para a nuvem via /api/batch-evaluate (compativel com qualquer revisao do container)
            c_sids = {}
            for cw, c_item in cloud_vocab.items():
                for cac in c_item.get("acepcoes", []):
                    if cac.get("sentido_id"):
                        c_sids[cac["sentido_id"]] = cac.get("status")

            delta_items = []
            with LOCK:
                for lw, l_item in KNOWLEDGE_MAP.get("mapa_vocabulario", {}).items():
                    for lac in l_item.get("acepcoes", []):
                        sid = lac.get("sentido_id")
                        if sid and (sid not in c_sids or c_sids[sid] != lac.get("status")):
                            delta_items.append({
                                "word": l_item.get("termo", lw),
                                "status": lac.get("status", "conhecido"),
                                "id": sid,
                                "pos": lac.get("pos", ""),
                                "definition_en": lac.get("definicao", ""),
                                "definition_pt": lac.get("definicao_pt", ""),
                                "example_1": lac.get("frase_i1") or lac.get("frase_exemplo", "")
                            })

            pushed_updates = 0
            if delta_items:
                batch_url = f"{cloud_url}/api/batch-evaluate"
                payload_bytes = json.dumps({"items": delta_items, "subdeck": "02k"}, ensure_ascii=False).encode("utf-8")
                req_post = urllib.request.Request(
                    batch_url,
                    data=payload_bytes,
                    headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "LexiSync-Desktop/2.0"},
                    method="POST"
                )
                with urllib.request.urlopen(req_post, timeout=15.0) as res_post:
                    _ = res_post.read()
                pushed_updates = len(delta_items)

            total_terms = len(KNOWLEDGE_MAP.get("mapa_vocabulario", {}))
            self.send_json({
                "success": True,
                "pulled_updates": pulled_updates,
                "pushed_updates": pushed_updates,
                "total_terms": total_terms,
                "stats": KNOWLEDGE_MAP.get("estatisticas", {}),
                "message": f"Sincronizacao bidirecional concluida ({total_terms} termos unificados | +{pulled_updates} da nuvem, +{pushed_updates} enviados)!"
            })
        except Exception as e:
            self.send_json({"success": False, "error": str(e), "message": f"Falha ao sincronizar com a nuvem: {e}"}, 500)

    def handle_api_auto_approve_cognates(self, data):
        """Avalia lista de palavras com TypeSafe Jev e auto-aprova cognatos transparentes."""
        words_list = data.get("words", [])
        if not words_list:
            self.send_json({"error": "Lista de palavras vazia"}, 400)
            return

        vocab_map = KNOWLEDGE_MAP.setdefault("mapa_vocabulario", {})
        now_iso = datetime.now().isoformat()
        approved = []

        for w_item in words_list:
            w = w_item.strip().lower()
            if not w:
                continue
            if w in vocab_map and vocab_map[w].get("status_geral") in ["conhecido", "desconhecido", "duvida"]:
                continue

            analysis = analyze_word_with_jev(w)
            if analysis and analysis.get("cognate_type") == "transparent" and analysis.get("cognate_confidence", 0) >= 0.80:
                vocab_map[w] = {
                    "termo": w,
                    "status_geral": "conhecido",
                    "acepcoes": [
                        {
                            "sentido_id": f"{w}_jev_cognate",
                            "pos": "cognato",
                            "definicao": f"Cognato transparente analisado pela Jev AI ({int(analysis['cognate_confidence']*100)}% de certeza)",
                            "status": "conhecido",
                            "confirmado_em": now_iso
                        }
                    ],
                    "collocations": [],
                    "observacoes": f"Auto-aprovado via TypeSafe Jev (Cognato Transparente, conf={analysis['cognate_confidence']})"
                }
                approved.append({
                    "word": w,
                    "confidence": analysis["cognate_confidence"],
                    "risk": analysis.get("confusion_risk", 0)
                })

        if approved:
            save_knowledge_map_memory()

        self.send_json({
            "success": True,
            "approved_count": len(approved),
            "approved_words": approved,
            "stats": KNOWLEDGE_MAP.get("estatisticas")
        })

    def handle_api_auto_approve_functional(self, data):
        vocab_map = KNOWLEDGE_MAP.setdefault("mapa_vocabulario", {})
        now_iso = datetime.now().isoformat()
        count = 0
        for w in PURE_FUNCTION_WORDS:
            if w not in vocab_map:
                vocab_map[w] = {
                    "termo": w,
                    "status_geral": "conhecido",
                    "acepcoes": [
                        {
                            "sentido_id": f"{w}_base",
                            "pos": "functional",
                            "definicao": "Gramática básica consolidada",
                            "status": "conhecido",
                            "confirmado_em": now_iso
                        }
                    ],
                    "collocations": [],
                    "observacoes": "Auto-aprovado como gramática elementar"
                }
                count += 1
            else:
                vocab_map[w]["status_geral"] = "conhecido"
        save_knowledge_map_memory()
        print(f"✓ {count} termos gramaticais consolidados no mapa!")
        self.send_json({"success": True, "count": count, "stats": KNOWLEDGE_MAP.get("estatisticas")})

    def handle_api_words(self, query):
        """Ultra-rápido: zero chamadas síncronas de rede externa!"""
        subdeck = query.get("subdeck", ["01k"])[0]
        status_filter = query.get("status", ["pending"])[0]
        pos_filter = query.get("pos", ["all"])[0]
        skip_functional = query.get("skip_functional", ["true"])[0].lower() == "true"
        group_by_word = query.get("group_by_word", ["true"])[0].lower() == "true"
        search = query.get("search", [""])[0].lower().strip()
        limit = int(query.get("limit", [25])[0])
        offset = int(query.get("offset", [0])[0])

        is_searching = bool(search)
        if is_searching or subdeck == "all":
            entries = MWLD_ENTRIES
        else:
            entries = MWLD_BY_SUBDECK.get(subdeck, [])

        vocab_map = KNOWLEDGE_MAP.get("mapa_vocabulario", {})

        filtered = []
        seen_keys = set()

        search_boundary_regex = None
        if is_searching:
            try:
                search_boundary_regex = re.compile(rf'\b{re.escape(search)}\b', re.IGNORECASE)
            except Exception:
                search_boundary_regex = None

        for e in entries:
            w_lower = e["word"].lower().strip()
            pos_lower = e["pos"].lower().strip()
            ex1_raw = e.get("example_1", "")
            ex2_raw = e.get("example_2", "")
            def_raw = e.get("definition_en", "")

            # Se NÃO estiver buscando termo específico, aplica filtros de ruído e agrupamento
            if not is_searching:
                if skip_functional:
                    if w_lower in PURE_FUNCTION_WORDS:
                        continue
                    if w_lower.startswith("-") or w_lower.endswith("-"):
                        continue
                    if "prefix" in pos_lower or "suffix" in pos_lower or "combining form" in pos_lower:
                        continue

                key = w_lower if group_by_word else (w_lower, pos_lower)
                if group_by_word and key in seen_keys:
                    continue
            else:
                # Na busca global, procuramos no headword, na definição e em TODAS as frases de exemplo!
                if not (search in w_lower or search in ex1_raw.lower() or search in ex2_raw.lower() or search in def_raw.lower()):
                    continue

            if pos_filter != "all":
                if pos_filter.lower() not in pos_lower:
                    continue

            current_status = "pending"
            current_ac = None
            if w_lower in vocab_map:
                t_data = vocab_map[w_lower]
                for ac in t_data.get("acepcoes", []):
                    if ac.get("sentido_id") == e["id"] or ac.get("sentido_id") == f"{w_lower}_base":
                        current_status = ac.get("status", "pending")
                        current_ac = ac
                        break
                    elif ac.get("status") in ["desconhecido", "duvida"]:
                        current_status = ac.get("status")
                        current_ac = ac
                if current_status == "pending" and t_data.get("status_geral") in ["conhecido", "em_estudo"]:
                    current_status = t_data.get("status_geral")

            # Filtro de status: se for busca ativa e o filtro estiver no padrão "pending",
            # permitimos todos os resultados para que o usuário encontre qualquer palavra no banco.
            if is_searching and status_filter == "pending":
                pass
            elif status_filter == "pending" and current_status != "pending":
                continue
            elif status_filter == "desconhecido" and current_status != "desconhecido":
                continue
            elif status_filter == "duvida" and current_status != "duvida":
                continue
            elif status_filter == "conhecido" and current_status != "conhecido":
                continue

            # Cálculo de relevância de busca
            search_score = 99
            if is_searching:
                if w_lower == search:
                    search_score = 0
                elif w_lower.startswith(search):
                    search_score = 1
                elif search in w_lower:
                    search_score = 2
                elif search_boundary_regex and (search_boundary_regex.search(ex1_raw) or search_boundary_regex.search(ex2_raw)):
                    search_score = 3
                elif search in ex1_raw.lower() or search in ex2_raw.lower():
                    search_score = 4
                elif search_boundary_regex and search_boundary_regex.search(def_raw):
                    search_score = 5
                else:
                    search_score = 6

            pt_def = ""
            if current_ac and current_ac.get("definicao_pt"):
                pt_def = current_ac.get("definicao_pt")
            elif e["definition_en"] in TRANSLATIONS_CACHE:
                pt_def = TRANSLATIONS_CACHE[e["definition_en"]]

            # Tradução contextual das frases de exemplo com palavra marcada
            tagged_ex1 = tag_sentence_for_translation(e["example_1"], e["word"]) if e.get("example_1") else ""
            clean_ex1 = re.sub(r'<[^>]+>', '', e["example_1"]).strip() if e.get("example_1") else ""
            ex1_pt = ""
            if tagged_ex1:
                cached1 = TRANSLATIONS_CACHE.get(tagged_ex1) or ""
                if cached1 and ("<b" in cached1 or "<i" in cached1):
                    ex1_pt = clean_portuguese_tag(cached1, e["word"])
                else:
                    TRANSLATE_QUEUE.put(tagged_ex1)

            tagged_ex2 = tag_sentence_for_translation(e["example_2"], e["word"]) if e.get("example_2") else ""
            clean_ex2 = re.sub(r'<[^>]+>', '', e["example_2"]).strip() if e.get("example_2") else ""
            ex2_pt = ""
            if tagged_ex2:
                cached2 = TRANSLATIONS_CACHE.get(tagged_ex2) or ""
                if cached2 and ("<b" in cached2 or "<i" in cached2):
                    ex2_pt = clean_portuguese_tag(cached2, e["word"])
                else:
                    TRANSLATE_QUEUE.put(tagged_ex2)

            # Detecção Preventiva de Falso Cognato (Dicionário + Jev System One)
            false_cog = FALSE_COGNATES.get(w_lower, "")
            if not false_cog and w_lower in JEV_CACHE:
                j_entry = JEV_CACHE[w_lower]
                if j_entry.get("cognate_type") == "false_friend" or j_entry.get("confusion_risk", 0) >= 0.70:
                    conf = int(j_entry.get("cognate_confidence", 0.8) * 100)
                    false_cog = f"Alerta Jev ({conf}% conf.): Falso cognato / risco alto de confusão para falantes de português!"
            
            # Detecção de Tema Contextual das Frases
            sentence_theme_1 = detect_sentence_theme(clean_ex1 or e["example_1"], e["word"])
            sentence_theme_2 = detect_sentence_theme(clean_ex2 or e.get("example_2", ""), e["word"]) if e.get("example_2") else sentence_theme_1

            # Compilar todas as frases disponíveis (MWLD + Mairo Vergara nativo)
            word_sentences = []
            if e.get("example_1"):
                word_sentences.append({
                    "en": e["example_1"],
                    "pt": ex1_pt,
                    "source": "Dicionário MWLD",
                    "theme": sentence_theme_1,
                    "audio": e.get("audio_url", "")
                })
            if e.get("example_2"):
                word_sentences.append({
                    "en": e["example_2"],
                    "pt": ex2_pt,
                    "source": "Dicionário MWLD",
                    "theme": sentence_theme_2,
                    "audio": e.get("audio_url", "")
                })
            mairo_matches = MAIRO_SENTENCES_BY_KEYWORD.get(w_lower, []) or MAIRO_SENTENCES_BY_WORD.get(w_lower, [])
            for m in mairo_matches[:3]:
                word_sentences.append({
                    "en": m.get("en", ""),
                    "pt": m.get("pt", ""),
                    "source": "Mairo Vergara",
                    "theme": m.get("theme", "Conversação"),
                    "audio": m.get("audio", "")
                })

            filtered.append({
                "id": e["id"],
                "note_id": e.get("note_id", ""),
                "subdeck": e.get("subdeck", subdeck),
                "word": e["word"],
                "pos": e.get("pos", ""),
                "ipa": e.get("ipa", ""),
                "audio_url": e.get("audio_url", ""),
                "definition_en": e.get("definition_en", ""),
                "definition_pt": pt_def,
                "example_1": e.get("example_1", ""),
                "example_1_pt": ex1_pt,
                "example_2": e.get("example_2", ""),
                "example_2_pt": ex2_pt,
                "sentences": word_sentences,
                "false_cognate": false_cog,
                "theme": sentence_theme_1,
                "theme_1": sentence_theme_1,
                "theme_2": sentence_theme_2,
                "is_chunk": e.get("is_chunk", False),
                "chunk_type": e.get("chunk_type", ""),
                "status": current_status,
                "_score": search_score
            })
            if not is_searching and group_by_word:
                seen_keys.add(key)

        if is_searching:
            filtered.sort(key=lambda x: (
                x.get("_score", 99),
                x["subdeck"],
                x["word"].lower()
            ))

        total_filtered = len(filtered)
        paginated = filtered[offset:offset+limit]

        # Garantir tradução instantânea dos primeiros itens da tela com tag preservada
        # Para decks de mídia (frases novas inéditas), enfileira em background para abertura instantânea (<10ms)
        allow_sync_tx = not subdeck.startswith("media:")
        for idx, item in enumerate(paginated):
            if (not item.get("example_1_pt") or ("<b" not in item.get("example_1_pt") and "<i" not in item.get("example_1_pt"))) and item.get("example_1"):
                tagged_ex = tag_sentence_for_translation(item["example_1"], item["word"])
                if tagged_ex:
                    if allow_sync_tx and idx < 4:
                        t_pt = translate_to_pt_sync(tagged_ex)
                        if t_pt:
                            cleaned_t1 = clean_portuguese_tag(t_pt, item["word"])
                            item["example_1_pt"] = cleaned_t1
                            TRANSLATIONS_CACHE[tagged_ex] = cleaned_t1
                    else:
                        TRANSLATE_QUEUE.put(tagged_ex)

            if (not item.get("example_2_pt") or ("<b" not in item.get("example_2_pt") and "<i" not in item.get("example_2_pt"))) and item.get("example_2"):
                tagged_ex2 = tag_sentence_for_translation(item["example_2"], item["word"])
                if tagged_ex2:
                    if allow_sync_tx and idx < 3:
                        t_pt2 = translate_to_pt_sync(tagged_ex2)
                        if t_pt2:
                            cleaned_t2 = clean_portuguese_tag(t_pt2, item["word"])
                            item["example_2_pt"] = cleaned_t2
                            TRANSLATIONS_CACHE[tagged_ex2] = cleaned_t2
                    else:
                        TRANSLATE_QUEUE.put(tagged_ex2)

            if not item.get("definition_pt") and item.get("definition_en"):
                if allow_sync_tx and idx < 4:
                    t_def = translate_to_pt_sync(item["definition_en"])
                    if t_def:
                        item["definition_pt"] = t_def
                else:
                    TRANSLATE_QUEUE.put(item["definition_en"])

            # Anexar frases enriquecidas do acervo do Mairo Vergara (amplia o escopo de escolhas)
            sentences_pool = []
            if item.get("example_1"):
                sentences_pool.append({
                    "en": item["example_1"],
                    "pt": item.get("example_1_pt", ""),
                    "audio": item.get("audio_url", ""),
                    "source": "Dicionário MWLD",
                    "theme": item.get("theme_1", "Conversação & Geral"),
                    "nid": None
                })
            if item.get("example_2"):
                sentences_pool.append({
                    "en": item["example_2"],
                    "pt": item.get("example_2_pt", ""),
                    "audio": item.get("audio_url", ""),
                    "source": "Dicionário MWLD",
                    "theme": item.get("theme_2", "Conversação & Geral"),
                    "nid": None
                })

            mairo_matches = get_mairo_sentences_for_word(item["word"], limit=6)
            for m in mairo_matches:
                sentences_pool.append({
                    "en": m["en"],
                    "pt": m["pt"],
                    "audio": f"/media/{urllib.parse.quote(m['audio'])}" if m["audio"] else "",
                    "source": "Mairo Vergara",
                    "theme": f"🎙️ {m['theme']}",
                    "nid": m["nid"]
                })

            item["sentences"] = sentences_pool
            item["total_sentences"] = len(sentences_pool)
            item["has_mairo"] = len(mairo_matches) > 0

        if is_searching:
            evaluated_in_search = sum(1 for x in filtered if x["status"] != "pending")
            cefr_data = {"code": "Global", "label": "Busca Global", "desc": f"Resultados para '{search}' em todo o acervo (66k notas)"}
            stats_subdeck = "Global (66k)"
            user_lvl = get_user_cefr_status()
            deck_stats = {
                "subdeck": stats_subdeck,
                "total": total_filtered,
                "evaluated": evaluated_in_search,
                "remaining": max(0, total_filtered - evaluated_in_search),
                "percent": int((evaluated_in_search / total_filtered * 100) if total_filtered > 0 else 0),
                "cefr": cefr_data,
                "user_level": user_lvl
            }
        else:
            deck_stats = get_deck_progress(subdeck)

        self.send_json({
            "total": total_filtered,
            "offset": offset,
            "limit": limit,
            "words": paginated,
            "deck_stats": deck_stats
        })

    def handle_api_evaluate(self, data):
        word = data.get("word", "").strip()
        status = data.get("status", "").strip()
        sentido_id = data.get("id", f"{word}_custom")
        pos = data.get("pos", "")
        def_en = data.get("definition_en", "")
        def_pt = data.get("definition_pt", "")
        ex = data.get("example_1", "")

        if not word or not status:
            self.send_json({"error": "Parâmetros incompletos"}, 400)
            return

        w_norm = word.lower()
        vocab_map = KNOWLEDGE_MAP.setdefault("mapa_vocabulario", {})

        if w_norm not in vocab_map:
            vocab_map[w_norm] = {
                "termo": word,
                "status_geral": status,
                "acepcoes": [],
                "collocations": [],
                "observacoes": "Classificado via Web Reviewer"
            }

        vocab_map[w_norm]["status_geral"] = status

        found = False
        for ac in vocab_map[w_norm].get("acepcoes", []):
            if ac.get("sentido_id") == sentido_id or (ac.get("definicao") and ac.get("definicao") == def_en):
                ac["status"] = status
                ac["confirmado_em"] = datetime.now().isoformat()
                if def_en: ac["definicao"] = def_en
                if def_pt: ac["definicao_pt"] = def_pt
                if ex:
                    ac["frase_exemplo"] = ex
                    if not ac.get("frase_i1"):
                        ac["frase_i1"] = ex
                found = True
                break

        if not found:
            vocab_map[w_norm]["acepcoes"].append({
                "sentido_id": sentido_id,
                "pos": pos,
                "definicao": def_en,
                "definicao_pt": def_pt,
                "status": status,
                "frase_exemplo": ex,
                "frase_i1": ex,
                "confirmado_em": datetime.now().isoformat()
            })

        save_knowledge_map_memory()
        subdeck = data.get("subdeck", "01k")
        deck_stats = get_deck_progress(subdeck)
        self.send_json({
            "success": True,
            "word": word,
            "status": status,
            "stats": KNOWLEDGE_MAP.get("estatisticas"),
            "deck_stats": deck_stats
        })

    def handle_api_revert_evaluate(self, data):
        word = data.get("word", "").strip()
        sentido_id = data.get("id", "")
        previous_status = data.get("previous_status")
        subdeck = data.get("subdeck", "01k")

        if not word:
            self.send_json({"error": "Parâmetro word ausente"}, 400)
            return

        w_norm = word.lower()
        vocab_map = KNOWLEDGE_MAP.setdefault("mapa_vocabulario", {})

        if w_norm in vocab_map:
            if not previous_status:
                # O item era pendente/não avaliado antes: remover a acepção avaliada
                if sentido_id:
                    vocab_map[w_norm]["acepcoes"] = [
                        ac for ac in vocab_map[w_norm].get("acepcoes", [])
                        if ac.get("sentido_id") != sentido_id
                    ]
                # Se não sobrou nenhuma outra acepção, remove o termo do mapa
                if not vocab_map[w_norm].get("acepcoes"):
                    del vocab_map[w_norm]
                else:
                    vocab_map[w_norm]["status_geral"] = vocab_map[w_norm]["acepcoes"][0].get("status", "pending")
            else:
                # Restaura o status anterior
                vocab_map[w_norm]["status_geral"] = previous_status
                for ac in vocab_map[w_norm].get("acepcoes", []):
                    if ac.get("sentido_id") == sentido_id or not sentido_id:
                        ac["status"] = previous_status
                        break

        save_knowledge_map_memory()
        deck_stats = get_deck_progress(subdeck)
        self.send_json({
            "success": True,
            "word": word,
            "reverted_to": previous_status,
            "stats": KNOWLEDGE_MAP.get("estatisticas"),
            "deck_stats": deck_stats
        })

    def handle_api_batch_evaluate(self, data):
        items = data.get("items", [])
        if not items:
            self.send_json({"error": "Nenhum item recebido"}, 400)
            return

        vocab_map = KNOWLEDGE_MAP.setdefault("mapa_vocabulario", {})
        now_iso = datetime.now().isoformat()

        for it in items:
            word = it.get("word", "").strip()
            status = it.get("status", "").strip()
            sentido_id = it.get("id", f"{word}_batch")
            pos = it.get("pos", "")
            def_en = it.get("definition_en", "")
            def_pt = it.get("definition_pt", "")
            ex = it.get("example_1", "")

            if not word or not status: continue
            w_norm = word.lower()

            if w_norm not in vocab_map:
                vocab_map[w_norm] = {
                    "termo": word,
                    "status_geral": status,
                    "acepcoes": [],
                    "collocations": [],
                    "observacoes": "Classificado via Web Reviewer (Lote)"
                }

            found = False
            for ac in vocab_map[w_norm].get("acepcoes", []):
                if ac.get("sentido_id") == sentido_id or ac.get("definicao") == def_en:
                    ac["status"] = status
                    ac["confirmado_em"] = now_iso
                    if def_pt: ac["definicao_pt"] = def_pt
                    if ex: ac["frase_exemplo"] = ex
                    found = True
                    break

            if not found:
                vocab_map[w_norm]["acepcoes"].append({
                    "sentido_id": sentido_id,
                    "pos": pos,
                    "definicao": def_en,
                    "definicao_pt": def_pt,
                    "status": status,
                    "frase_exemplo": ex,
                    "confirmado_em": now_iso
                })

        save_knowledge_map_memory()
        subdeck = data.get("subdeck", "01k")
        deck_stats = get_deck_progress(subdeck)
        self.send_json({
            "success": True,
            "count": len(items),
            "stats": KNOWLEDGE_MAP.get("estatisticas"),
            "deck_stats": deck_stats
        })

    def handle_api_mark_remaining_known(self, data):
        subdeck = data.get("subdeck", "01k")
        vocab_map = KNOWLEDGE_MAP.setdefault("mapa_vocabulario", {})
        now_iso = datetime.now().isoformat()

        entries = MWLD_ENTRIES if subdeck == "all" else MWLD_BY_SUBDECK.get(subdeck, [])

        count_marked = 0
        seen_words = set()

        for e in entries:
            w_lower = e["word"].lower().strip()
            if w_lower in PURE_FUNCTION_WORDS or w_lower.startswith("-") or w_lower.endswith("-"):
                continue
            pos_lower = e.get("pos", "").lower()
            if "prefix" in pos_lower or "suffix" in pos_lower or "combining form" in pos_lower:
                continue

            if w_lower in seen_words:
                continue
            seen_words.add(w_lower)

            # Verificar se já tem status avaliado (conhecido, desconhecido, duvida, em_estudo)
            is_evaluated = False
            if w_lower in vocab_map:
                t_data = vocab_map[w_lower]
                st = t_data.get("status_geral")
                if st in ["conhecido", "desconhecido", "duvida", "em_estudo"]:
                    is_evaluated = True
                else:
                    for ac in t_data.get("acepcoes", []):
                        if ac.get("status") in ["conhecido", "desconhecido", "duvida", "em_estudo"]:
                            is_evaluated = True
                            break

            # Se não estiver avaliado (ou seja, pendente), marca como conhecido!
            if not is_evaluated:
                if w_lower not in vocab_map:
                    vocab_map[w_lower] = {
                        "termo": e["word"],
                        "status_geral": "conhecido",
                        "acepcoes": [
                            {
                                "sentido_id": e["id"],
                                "pos": e.get("pos", ""),
                                "definicao": e.get("definition_en", ""),
                                "status": "conhecido",
                                "frase_exemplo": e.get("example_1", ""),
                                "confirmado_em": now_iso
                            }
                        ],
                        "collocations": [],
                        "observacoes": f"Aprovado em massa (Restantes do Deck {subdeck})"
                    }
                else:
                    vocab_map[w_lower]["status_geral"] = "conhecido"
                    if not vocab_map[w_lower].get("acepcoes"):
                        vocab_map[w_lower]["acepcoes"] = [
                            {
                                "sentido_id": e["id"],
                                "pos": e.get("pos", ""),
                                "definicao": e.get("definition_en", ""),
                                "status": "conhecido",
                                "frase_exemplo": e.get("example_1", ""),
                                "confirmado_em": now_iso
                            }
                        ]
                    else:
                        for ac in vocab_map[w_lower]["acepcoes"]:
                            if ac.get("status") in [None, "", "pending"]:
                                ac["status"] = "conhecido"
                                ac["confirmado_em"] = now_iso
                count_marked += 1

        save_knowledge_map_memory()
        deck_stats = get_deck_progress(subdeck)

        # Trigger AnkiConnect sync
        try:
            req = urllib.request.Request(
                ANKI_URL,
                data=json.dumps({"action": "sync", "params": {}, "version": 6}).encode("utf-8"),
                headers={"Content-Type": "application/json"}
            )
            urllib.request.urlopen(req, timeout=3.0)
        except Exception:
            pass

        self.send_json({
            "success": True,
            "count": count_marked,
            "subdeck": subdeck,
            "deck_stats": deck_stats,
            "stats": KNOWLEDGE_MAP.get("estatisticas")
        })

    def handle_api_flag_intruder(self, data):
        intruder = data.get("intruder", "").lower().strip()
        target_word = data.get("target_word", "").lower().strip()
        if not intruder:
            self.send_json({"error": "Nenhuma palavra intrusa fornecida"}, 400)
            return

        vocab_map = KNOWLEDGE_MAP.setdefault("mapa_vocabulario", {})
        now_iso = datetime.now().isoformat()

        if intruder not in vocab_map:
            vocab_map[intruder] = {
                "termo": intruder,
                "status_geral": "desconhecido",
                "acepcoes": [
                    {
                        "sentido_id": f"{intruder}_flagged_{int(time.time())}",
                        "pos": "geral",
                        "definicao": f"Palavra intrusa identificada no contexto de '{target_word}'",
                        "definicao_pt": f"Identificada durante estudo de '{target_word}'",
                        "status": "desconhecido",
                        "frase_exemplo": "",
                        "observacao_aluno": f"Sinalizado como obstáculo I+2 em '{target_word}'",
                        "confirmado_em": now_iso
                    }
                ],
                "collocations": [],
                "observacoes": f"Sinalizado como obstáculo I+2 durante triagem de '{target_word}'"
            }
        else:
            vocab_map[intruder]["status_geral"] = "desconhecido"
            if not vocab_map[intruder].get("acepcoes"):
                vocab_map[intruder]["acepcoes"] = []
            vocab_map[intruder]["acepcoes"].append({
                "sentido_id": f"{intruder}_flagged_{int(time.time())}",
                "pos": "geral",
                "definicao": f"Acepção intrusa em '{target_word}'",
                "definicao_pt": f"Identificada durante estudo de '{target_word}'",
                "status": "desconhecido",
                "confirmado_em": now_iso
            })

        save_knowledge_map_memory()
        print(f"🚩 Palavra intrusa '{intruder}' registrada como Gap I+1!")
        self.send_json({"success": True, "intruder": intruder, "target_word": target_word, "stats": KNOWLEDGE_MAP.get("estatisticas")})

    def handle_api_youtube_transcript(self, query):
        video_id = ""
        raw_val = query.get("v", [""])[0] or query.get("videoId", [""])[0] or query.get("url", [""])[0]
        raw_val = raw_val.strip()

        match = re.search(r"(?:youtu\.be/|youtube\.com/(?:embed/|v/|watch\?v=|watch\?.+&v=))([\w-]{11})", raw_val)
        if match:
            video_id = match.group(1)
        elif len(raw_val) == 11 and re.match(r"^[\w-]+$", raw_val):
            video_id = raw_val

        if not video_id:
            self.send_json({"success": False, "error": "ID ou URL do YouTube inválida."}, 400)
            return

        try:
            from youtube_transcript_api import YouTubeTranscriptApi
            api = YouTubeTranscriptApi()
            raw_cues = api.fetch(video_id)

            segments = []
            cur_seg = None

            for cue in raw_cues:
                text = (getattr(cue, "text", "") or "").replace("\n", " ").strip()
                if not text:
                    continue
                start = round(float(getattr(cue, "start", 0.0)), 2)
                duration = round(float(getattr(cue, "duration", 0.0)), 2)
                end = round(start + duration, 2)

                if cur_seg:
                    time_gap = start - cur_seg["end"]
                    cur_text = cur_seg["en"]
                    ends_punct = cur_text and cur_text[-1] in ".?!;"

                    if time_gap < 1.2 and not ends_punct and len(cur_text.split()) < 12:
                        cur_seg["en"] = f"{cur_text} {text}"
                        cur_seg["end"] = end
                        continue
                    else:
                        segments.append(cur_seg)
                        cur_seg = None

                cur_seg = {
                    "start": start,
                    "end": end,
                    "en": text,
                    "pt": ""
                }

            if cur_seg:
                segments.append(cur_seg)

            self.send_json({
                "success": True,
                "videoId": video_id,
                "total": len(segments),
                "segments": segments
            })
        except Exception as e:
            self.send_json({
                "success": False,
                "error": f"Não foi possível obter a legenda do YouTube: {str(e)}"
            }, 500)

    def handle_api_gaps(self):
        gaps = []
        needs_save = False
        known_set, unknown_set = get_user_vocab_profile()

        for termo, data in KNOWLEDGE_MAP.get("mapa_vocabulario", {}).items():
            for ac in data.get("acepcoes", []):
                st = ac.get("status")
                if st in ("desconhecido", "duvida"):
                    frase = ac.get("frase_i1") or ac.get("frase_exemplo", "")
                    def_en = ac.get("definicao", "")
                    def_pt = ac.get("definicao_pt", "")

                    # Avaliar conformidade i+1 da frase atual
                    extra_cnt, unknowns_list, is_strict = evaluate_sentence_i1(frase, termo, known_set, unknown_set)
                    has_sentence = is_strict
                    has_def = is_valid_definition(def_en)

                    is_ready = bool(has_sentence and has_def)

                    card_id = ac.get("card_id")
                    injetado_em = ac.get("injetado_em")
                    if card_id or injetado_em:
                        status_label = "injetado"
                    elif not is_ready:
                        status_label = "aguardando_frase"
                    else:
                        status_label = "pronto"

                    prio, idx, s_name = get_term_importance(termo)
                    prio_label = f"★ Top {s_name.upper()}" if prio <= 10 else f"Deck {s_name.upper()}"
                    intruders = [u[0] for u in unknowns_list]
                    i_level = "i+1" if extra_cnt == 0 else f"i+{extra_cnt + 1}"

                    gaps.append({
                        "termo": termo,
                        "termo_display": data.get("termo", termo),
                        "sentido_id": ac.get("sentido_id"),
                        "pos": ac.get("pos", ""),
                        "definicao": def_en,
                        "definicao_pt": def_pt,
                        "frase": frase,
                        "card_id": card_id,
                        "confirmado_em": ac.get("confirmado_em"),
                        "status": st,
                        "is_ready": is_ready,
                        "status_label": status_label,
                        "has_sentence": has_sentence,
                        "has_def": has_def,
                        "subdeck": s_name,
                        "importance_prio": prio,
                        "importance_idx": idx,
                        "priority_label": prio_label,
                        "is_strict_i1": is_strict,
                        "extra_unknowns_count": extra_cnt,
                        "extra_unknowns": intruders,
                        "i_level": i_level
                    })

        if needs_save:
            save_knowledge_map_memory()

        # Ordenar:
        # 1. Prontos primeiro, rigorosamente por IMPORTÂNCIA (prio, idx) -> Top 1k e maior frequência no topo!
        # 2. Aguardando frase, também por importância
        # 3. Injetados no final, ordenados por recência
        def gap_sort_key(g):
            label = g["status_label"]
            prio = g.get("importance_prio", 99)
            idx = g.get("importance_idx", 999999)
            if label == "pronto":
                return (0, prio, idx)
            elif label == "aguardando_frase":
                return (1, prio, idx)
            else:
                ts = 0
                if g.get("confirmado_em"):
                    try:
                        ts = datetime.fromisoformat(g["confirmado_em"]).timestamp()
                    except Exception:
                        pass
                return (2, -ts)

        gaps.sort(key=gap_sort_key)

        ready_count = sum(1 for g in gaps if g["status_label"] == "pronto")
        waiting_count = sum(1 for g in gaps if g["status_label"] == "aguardando_frase")
        injected_count = sum(1 for g in gaps if g["status_label"] == "injetado")

        self.send_json({
            "gaps": gaps,
            "total": len(gaps),
            "ready_count": ready_count,
            "waiting_count": waiting_count,
            "injected_count": injected_count
        })

    def handle_api_analytics(self):
        vocab_map = KNOWLEDGE_MAP.get("mapa_vocabulario", {})
        user_lvl = get_user_cefr_status()

        total_known = 0
        total_gaps = 0
        total_doubts = 0
        total_in_study = 0
        injected_cards = 0
        ready_i1 = 0
        waiting_i1 = 0
        pos_counts = {"verb": 0, "noun": 0, "adjective": 0, "adverb": 0, "chunk": 0, "other": 0}
        daily_counts = {}

        term_flags = {}
        for termo, t_data in vocab_map.items():
            st_gen = t_data.get("status_geral", "")
            acs = t_data.get("acepcoes", [])
            term_flags[termo] = [False, False]
            if not acs and st_gen:
                if st_gen == "conhecido":
                    total_known += 1
                elif st_gen == "desconhecido":
                    total_gaps += 1
                elif st_gen == "duvida":
                    total_doubts += 1
                elif st_gen == "em_estudo":
                    total_in_study += 1

            for ac in acs:
                st = ac.get("status", "")
                if st == "conhecido":
                    total_known += 1
                elif st == "desconhecido":
                    total_gaps += 1
                elif st == "duvida":
                    total_doubts += 1
                elif st == "em_estudo":
                    total_in_study += 1

                if ac.get("card_id") or ac.get("injetado_em"):
                    injected_cards += 1
                    term_flags[termo][0] = True
                elif st in ("desconhecido", "duvida"):
                    frase = ac.get("frase_i1") or ac.get("frase_exemplo") or ""
                    def_en = ac.get("definicao") or ""
                    if is_valid_i1_sentence(frase, termo) and is_valid_definition(def_en):
                        ready_i1 += 1
                        term_flags[termo][1] = True
                    else:
                        waiting_i1 += 1

                pos_raw = (ac.get("pos") or "").lower()
                if " " in termo.strip() or "phrasal" in pos_raw or "idiom" in pos_raw or "collocation" in pos_raw:
                    pos_counts["chunk"] += 1
                elif "verb" in pos_raw:
                    pos_counts["verb"] += 1
                elif "noun" in pos_raw:
                    pos_counts["noun"] += 1
                elif "adj" in pos_raw:
                    pos_counts["adjective"] += 1
                elif "adv" in pos_raw:
                    pos_counts["adverb"] += 1
                else:
                    pos_counts["other"] += 1

                conf_dt = (ac.get("confirmado_em") or "")[:10]
                if len(conf_dt) == 10 and conf_dt[4] == "-":
                    daily_counts[conf_dt] = daily_counts.get(conf_dt, 0) + 1

        count_mode = COUNT_SETTINGS.get("count_mode", lc.DEFAULT_MODE)
        unit_idx, unit_resolver = get_unit_index(count_mode)
        unit_totals = lc.user_unit_totals(
            vocab_map, count_mode, unit_resolver, {k: tuple(v) for k, v in term_flags.items()}
        )
        total_known = unit_totals["known"]
        total_gaps = unit_totals["gaps"]
        total_doubts = unit_totals["doubts"]
        total_in_study = unit_totals["in_study"]

        def _default_cefr_for_subdeck(sub):
            m = re.match(r"^(\d{2})k$", sub)
            if m:
                num = int(m.group(1))
                if num <= 15:
                    return {"code": "C1", "label": f"Top {num}.000", "desc": "Fluência Avançada Acadêmica/Literária"}
                return {"code": "C2", "label": f"Top {num}.000", "desc": "Domínio Nativo Raro e Erudito"}
            return {"code": "B2", "label": sub, "desc": ""}

        def compute_band_metrics(subdeck_list):
            bands = []
            for s in subdeck_list:
                entries = MWLD_BY_SUBDECK.get(s, [])
                cefr = CEFR_INFO.get(s) or _default_cefr_for_subdeck(s)
                if s in unit_idx.band_units:
                    cnt = lc.count_band(unit_idx, s, vocab_map)
                    u_total = cnt["total"]
                    u_known = cnt["known"] + cnt["in_study"]
                    u_eval = u_known + cnt["gaps"] + cnt["doubts"]
                    bands.append({
                        "subdeck": s,
                        "cefr_code": cefr.get("code", ""),
                        "label": cefr.get("label", s),
                        "desc": cefr.get("desc", ""),
                        "total": u_total,
                        "evaluated": u_eval,
                        "known": u_known,
                        "gaps": cnt["gaps"],
                        "doubts": cnt["doubts"],
                        "injected": cnt["injected"],
                        "remaining": max(0, u_total - u_eval),
                        "percent": round((u_eval / u_total * 100), 1) if u_total > 0 else 0.0,
                        "mastery_percent": round((u_known / u_eval * 100), 1) if u_eval > 0 else 0.0,
                    })
                    continue
                seen = set()
                b_known = 0
                b_gaps = 0
                b_doubts = 0
                b_injected = 0
                for e in entries:
                    w_low = e["word"].lower().strip()
                    if w_low in PURE_FUNCTION_WORDS or w_low.startswith("-") or w_low.endswith("-"):
                        continue
                    pos_low = e.get("pos", "").lower()
                    if "prefix" in pos_low or "suffix" in pos_low or "combining form" in pos_low:
                        continue
                    if w_low in seen:
                        continue
                    seen.add(w_low)
                    if w_low in vocab_map:
                        td = vocab_map[w_low]
                        st = td.get("status_geral")
                        has_inj = any(a.get("card_id") or a.get("injetado_em") for a in td.get("acepcoes", []))
                        if has_inj:
                            b_injected += 1
                        if st == "conhecido":
                            b_known += 1
                        elif st == "desconhecido":
                            b_gaps += 1
                        elif st == "duvida":
                            b_doubts += 1
                        elif st == "em_estudo":
                            b_known += 1
                tot = len(seen)
                eval_cnt = b_known + b_gaps + b_doubts
                rem = max(0, tot - eval_cnt)
                pct = round((eval_cnt / tot * 100), 1) if tot > 0 else 0.0
                mastery_pct = round((b_known / eval_cnt * 100), 1) if eval_cnt > 0 else 0.0
                bands.append({
                    "subdeck": s,
                    "cefr_code": cefr.get("code", ""),
                    "label": cefr.get("label", s),
                    "desc": cefr.get("desc", ""),
                    "total": tot,
                    "evaluated": eval_cnt,
                    "known": b_known,
                    "gaps": b_gaps,
                    "doubts": b_doubts,
                    "injected": b_injected,
                    "remaining": rem,
                    "percent": pct,
                    "mastery_percent": mastery_pct
                })
            return bands

        cefr_bands = compute_band_metrics(["01k", "02k", "03k", "04k", "05k", "06k", "07k", "08k", "09k", "10k"])
        adv_keys = [k for k in ["11k", "12k", "13k", "14k", "15k", "16k", "17k", "18k", "19k", "20k"] if k in MWLD_BY_SUBDECK]
        cefr_bands_advanced = compute_band_metrics(adv_keys)
        structures_bands = compute_band_metrics(["pv-top150", "pv-all", "collocations", "idioms"])

        # Estimativa empirica de compreensao textual (pesos de Zipf sobre corpus geral em ingles)
        zipf_weights = {
            "01k": 74.0, "02k": 8.8, "03k": 4.3, "04k": 2.6, "05k": 1.8,
            "06k": 1.3, "07k": 1.0, "08k": 0.8, "09k": 0.7, "10k": 0.6,
        }
        est_comp = 0.0
        for b in cefr_bands:
            w = zipf_weights.get(b["subdeck"], 0.0)
            ratio = (b["known"] / b["total"]) if b["total"] > 0 else 0.0
            est_comp += w * ratio
        for b in cefr_bands_advanced:
            ratio = (b["known"] / b["total"]) if b["total"] > 0 else 0.0
            est_comp += 0.35 * ratio
        estimated_text_comprehension_pct = round(min(99.4, est_comp), 1)
        known_unique_20k = sum(b["known"] for b in (cefr_bands + cefr_bands_advanced))
        chunk_known = sum(b["known"] for b in structures_bands)
        chunk_total = sum(b["total"] for b in structures_bands)
        if count_mode == "lemma_chunks":
            known_unique_20k += chunk_known

        lexical_comparison = []
        for m_id, m_info in lc.MODES.items():
            m_idx, _m_res = get_unit_index(m_id)
            m_known = 0
            m_total = 0
            for m_band in m_idx.band_units:
                m_cnt = lc.count_band(m_idx, m_band, vocab_map)
                m_known += m_cnt["known"] + m_cnt["in_study"]
                m_total += m_cnt["total"]
            if m_id == "lemma_chunks":
                m_known += chunk_known
                m_total += chunk_total
            lexical_comparison.append({
                "mode": m_id,
                "label": m_info["label"],
                "hint": m_info["hint"],
                "unit_plural": m_info["unit_plural"],
                "known": m_known,
                "total": m_total,
                "percent": round((m_known / m_total * 100), 1) if m_total else 0.0,
                "selected": m_id == count_mode,
            })

        # Mapa de consistencia de 84 dias (12 semanas) + streaks + somas 7d/30d
        today_dt = datetime.now(timezone.utc).date()
        heatmap_84d = []
        for offset in range(83, -1, -1):
            d_obj = today_dt - timedelta(days=offset)
            d_str = d_obj.isoformat()
            cnt = daily_counts.get(d_str, 0)
            heatmap_84d.append({
                "date": d_str,
                "count": cnt,
                "weekday": d_obj.weekday(),  # 0=Mon .. 6=Sun
            })
        last_7d_total = sum(x["count"] for x in heatmap_84d[-7:])
        last_30d_total = sum(x["count"] for x in heatmap_84d[-30:])
        active_days_84d = sum(1 for x in heatmap_84d if x["count"] > 0)

        current_streak = 0
        check_dt = today_dt
        if daily_counts.get(check_dt.isoformat(), 0) == 0:
            check_dt = today_dt - timedelta(days=1)
        while daily_counts.get(check_dt.isoformat(), 0) > 0:
            current_streak += 1
            check_dt = check_dt - timedelta(days=1)

        longest_streak = 0
        run_streak = 0
        prev_date = None
        for d_str in sorted(k for k, v in daily_counts.items() if v > 0):
            try:
                cur_date = datetime.strptime(d_str, "%Y-%m-%d").date()
            except Exception:
                continue
            if prev_date and (cur_date - prev_date).days == 1:
                run_streak += 1
            else:
                run_streak = 1
            if run_streak > longest_streak:
                longest_streak = run_streak
            prev_date = cur_date

        best_day_date, best_day_count = ("", 0)
        if daily_counts:
            best_day_date, best_day_count = max(daily_counts.items(), key=lambda kv: kv[1])

        # Telemetria de Listening (desacoplada) e Biblioteca
        lq_items = load_listening_queue()
        lq_active = sum(1 for it in lq_items if it.get("status", "active") == "active")
        lq_mastered = sum(1 for it in lq_items if it.get("status") == "mastered")
        lq_attempts = sum(int(it.get("attempts", 0)) for it in lq_items)
        lq_indep_hits = sum(int(it.get("independentHits", 0)) for it in lq_items)
        lib_videos = load_library_videos()

        # Gargalos de maior ROI (onde faltam termos nas faixas de maior impacto)
        roi_weights = {
            "01k": 10.0, "pv-top150": 9.2, "02k": 8.5, "03k": 7.0,
            "collocations": 6.5, "04k": 5.5, "idioms": 5.0, "05k": 4.2,
            "06k": 3.4, "07k": 2.8, "08k": 2.3, "09k": 1.9, "10k": 1.5,
        }
        priority_candidates = []
        for b in (cefr_bands + structures_bands):
            actionable = b["remaining"] + b["gaps"] + b["doubts"]
            if b["total"] <= 0 or actionable <= 0:
                continue
            w = roi_weights.get(b["subdeck"], 1.0)
            coverage_of_total = round((b["known"] / b["total"]) * 100, 1)
            score = round(w * (actionable / b["total"]) * 10, 2)
            priority_candidates.append({
                "subdeck": b["subdeck"],
                "label": b["label"],
                "cefr_code": b["cefr_code"],
                "known": b["known"],
                "gaps": b["gaps"] + b["doubts"],
                "remaining": b["remaining"],
                "total": b["total"],
                "coverage_pct": coverage_of_total,
                "roi_score": score,
            })
        priority_decks = sorted(priority_candidates, key=lambda x: x["roi_score"], reverse=True)[:5]

        jev_total = len(JEV_CACHE)
        jev_false_friends = sum(
            1 for v in JEV_CACHE.values()
            if isinstance(v, dict) and (v.get("cognate_type") == "false_friend" or (v.get("confusion_risk") or 0) >= 0.70)
        )

        sorted_days = sorted(daily_counts.items(), key=lambda x: x[0])[-14:]
        timeline = [{"date": d, "count": c} for d, c in sorted_days]

        total_eval_senses = total_known + total_gaps + total_doubts + total_in_study
        mastery_rate = round((total_known / total_eval_senses * 100), 1) if total_eval_senses > 0 else 0.0

        self.send_json({
            "success": True,
            "user_level": user_lvl,
            "totals": {
                "mapped_terms": len(vocab_map),
                "evaluated_senses": total_eval_senses,
                "known": total_known,
                "gaps": total_gaps,
                "doubts": total_doubts,
                "in_study": total_in_study,
                "injected_cards": injected_cards,
                "ready_i1": ready_i1,
                "waiting_i1": waiting_i1,
                "mastery_rate": mastery_rate,
                "estimated_text_comprehension_pct": estimated_text_comprehension_pct,
                "known_unique_20k": known_unique_20k,
                "evaluated_units": total_eval_senses,
                "unit_label": lc.MODES[count_mode]["unit_plural"],
                "total_indexed_mwld": len(MWLD_ENTRIES),
                "jev_analyzed": jev_total,
                "jev_false_friends": jev_false_friends + len(FALSE_COGNATES)
            },
            "activity_summary": {
                "current_streak": current_streak,
                "longest_streak": longest_streak,
                "last_7d_total": last_7d_total,
                "last_30d_total": last_30d_total,
                "active_days_84d": active_days_84d,
                "best_day": {"date": best_day_date, "count": best_day_count},
            },
            "heatmap_84d": heatmap_84d,
            "listening_stats": {
                "active_clips": lq_active,
                "mastered_clips": lq_mastered,
                "total_clips": len(lq_items),
                "total_attempts": lq_attempts,
                "independent_hits": lq_indep_hits,
                "saved_videos": len(lib_videos),
                "mined_books": len(MEDIA_DECKS),
            },
            "pipeline_funnel": {
                "evaluated": total_eval_senses,
                "captured_gaps": total_gaps + total_doubts + total_in_study,
                "validated_i1": unit_totals["ready"] + unit_totals["injected"],
                "injected_anki": unit_totals["injected"],
            },
            "count_mode": {**lc.mode_meta(count_mode), "family_level": COUNT_SETTINGS["family_level"]},
            "lexical_comparison": lexical_comparison,
            "priority_decks": priority_decks,
            "cefr_bands": cefr_bands,
            "cefr_bands_advanced": cefr_bands_advanced,
            "structures_bands": structures_bands,
            "pos_breakdown": pos_counts,
            "daily_timeline": timeline
        })

    def handle_api_count_mode_get(self):
        self.send_json({"success": True, **count_settings_payload()})

    def handle_api_count_mode_set(self, data):
        with COUNT_LOCK:
            if "mode" in data:
                if data.get("mode") not in lc.MODES:
                    self.send_json({"success": False, "error": "Modo de contagem invalido"}, 400)
                    return
                COUNT_SETTINGS["count_mode"] = data["mode"]
            if "family_level" in data:
                try:
                    lvl = int(data["family_level"])
                except (TypeError, ValueError):
                    lvl = None
                if lvl not in lc.FAMILY_LEVELS:
                    self.send_json({"success": False, "error": "Nivel de familia invalido"}, 400)
                    return
                COUNT_SETTINGS["family_level"] = lvl
        save_count_settings()
        threading.Thread(target=get_unit_index, args=(COUNT_SETTINGS["count_mode"],), daemon=True).start()
        self.send_json({"success": True, **count_settings_payload()})

    def handle_api_family_review(self, query):
        try:
            limit = max(1, min(300, int((query.get("limit") or ["60"])[0])))
        except (TypeError, ValueError):
            limit = 60
        _idx, resolver = get_unit_index(COUNT_SETTINGS["count_mode"])
        rows = resolver.family_review(KNOWLEDGE_MAP.get("mapa_vocabulario", {}).keys(), limit)
        self.send_json({"success": True, "family_level": COUNT_SETTINGS["family_level"], "rows": rows})

    def handle_api_family_override(self, data):
        derived = re.sub(r"[^a-z]", "", str(data.get("derived", "")).lower())
        action = data.get("action")
        if not derived or action not in ("split", "restore"):
            self.send_json({"success": False, "error": "Parametros invalidos"}, 400)
            return
        with COUNT_LOCK:
            splits = set(COUNT_SETTINGS["family_splits"])
            if action == "split":
                splits.add(derived)
            else:
                splits.discard(derived)
            COUNT_SETTINGS["family_splits"] = sorted(splits)
        save_count_settings()
        self.send_json({"success": True, "family_splits": COUNT_SETTINGS["family_splits"]})

    def handle_api_anki_hub(self):
        anki_connected = False
        anki_version = None
        deck_card_count = None
        target_deck = "\U0001f1ec\U0001f1e7 Ingl\u00eas::\U0001f3af Meu Estudo Ativo"

        try:
            req = urllib.request.Request(
                ANKI_URL,
                json.dumps({"action": "version", "version": 6, "params": {}}).encode("utf-8"),
                {"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=1.2) as res:
                out = json.loads(res.read().decode("utf-8"))
                if not out.get("error"):
                    anki_connected = True
                    anki_version = out.get("result")
        except Exception:
            anki_connected = False

        if anki_connected:
            try:
                cards = invoke_anki("findCards", query=f'"deck:{target_deck}"')
                deck_card_count = len(cards) if isinstance(cards, list) else 0
            except Exception:
                deck_card_count = None

        known_set, unknown_set = get_user_vocab_profile()
        ready_items = []
        waiting_items = []
        injected_items = []

        for termo, data in KNOWLEDGE_MAP.get("mapa_vocabulario", {}).items():
            w_disp = data.get("termo", termo)
            for ac in data.get("acepcoes", []):
                st = ac.get("status")
                card_id = ac.get("card_id")
                inj_at = ac.get("injetado_em")
                frase = ac.get("frase_i1") or ac.get("frase_exemplo") or ""
                def_en = ac.get("definicao") or ""
                def_pt = ac.get("definicao_pt") or ""
                prio, idx, s_name = get_term_importance(termo)

                mwld_matches = MWLD_BY_WORD.get(termo.lower(), [])
                audio_url = ac.get("audio_url") or (mwld_matches[0].get("audio_url", "") if mwld_matches else "")
                if ac.get("mairo_audio"):
                    audio_url = f"/media/{urllib.parse.quote(ac['mairo_audio'])}"

                clean_frase = re.sub(r"<[^>]+>", "", frase).strip()
                item_obj = {
                    "termo": termo,
                    "termo_display": w_disp,
                    "pos": ac.get("pos", ""),
                    "subdeck": s_name,
                    "prio": prio,
                    "idx": idx,
                    "status": st,
                    "definicao": def_en,
                    "definicao_pt": def_pt,
                    "frase": clean_frase,
                    "card_id": card_id,
                    "injetado_em": inj_at,
                    "confirmado_em": ac.get("confirmado_em"),
                    "audio_url": audio_url
                }

                if card_id or inj_at:
                    injected_items.append(item_obj)
                elif st in ("desconhecido", "duvida"):
                    _, _, is_strict = evaluate_sentence_i1(frase, termo, known_set, unknown_set)
                    if is_strict and is_valid_definition(def_en):
                        ready_items.append(item_obj)
                    else:
                        waiting_items.append(item_obj)

        ready_items.sort(key=lambda x: (x["prio"], x["idx"]))
        waiting_items.sort(key=lambda x: (x["prio"], x["idx"]))
        injected_items.sort(key=lambda x: x.get("injetado_em") or x.get("confirmado_em") or "", reverse=True)

        self.send_json({
            "success": True,
            "anki_connected": anki_connected,
            "anki_version": anki_version,
            "target_deck": "Ingles :: Meu Estudo Ativo",
            "deck_card_count": deck_card_count,
            "cloud_url": DEFAULT_CLOUD_URL,
            "last_map_update": KNOWLEDGE_MAP.get("ultima_atualizacao", ""),
            "pipeline": {
                "ready_count": len(ready_items),
                "waiting_count": len(waiting_items),
                "injected_count": len(injected_items),
                "total_queue": len(ready_items) + len(waiting_items)
            },
            "top_ready": ready_items[:40],
            "top_waiting": waiting_items[:25],
            "recent_injected": injected_items[:25]
        })

    def handle_api_immersion_playlist(self, query):
        source = (query.get("source", ["gaps"])[0] or "gaps").strip().lower()
        subdeck_filter = (query.get("subdeck", ["01k"])[0] or "01k").strip()
        try:
            limit = max(1, min(120, int(query.get("limit", [40])[0])))
        except ValueError:
            limit = 40

        tracks = []
        seen_sentences = set()
        vocab_map = KNOWLEDGE_MAP.get("mapa_vocabulario", {})

        def resolve_track_for_word(termo_key, w_display, ac_obj, fallback_subdeck="01k"):
            w_low = termo_key.lower().strip()
            frase_raw = ""
            frase_pt = ""
            def_en = ""
            def_pt = ""
            pos = ""
            ipa = ""
            audio_url = ""
            audio_type = "tts"

            if ac_obj:
                frase_raw = ac_obj.get("frase_i1") or ac_obj.get("frase_exemplo") or ""
                frase_pt = ac_obj.get("frase_pt") or ""
                def_en = ac_obj.get("definicao") or ""
                def_pt = ac_obj.get("definicao_pt") or ""
                pos = ac_obj.get("pos") or ""
                ipa = ac_obj.get("ipa") or ""
                if ac_obj.get("mairo_audio"):
                    audio_url = f"/media/{urllib.parse.quote(ac_obj['mairo_audio'])}"
                    audio_type = "sentence_native"
                elif ac_obj.get("audio_url"):
                    audio_url = ac_obj["audio_url"]
                    audio_type = "word_native"

            mairo_list = MAIRO_SENTENCES_BY_KEYWORD.get(w_low, []) or MAIRO_SENTENCES_BY_WORD.get(w_low, [])
            if mairo_list:
                m0 = mairo_list[0]
                if not frase_raw and m0.get("en"):
                    frase_raw = m0["en"]
                    frase_pt = m0.get("pt", frase_pt)
                if m0.get("audio") and audio_type != "sentence_native":
                    audio_url = f"/media/{urllib.parse.quote(m0['audio'])}"
                    audio_type = "sentence_native"
                    if m0.get("en"):
                        frase_raw = m0["en"]
                        frase_pt = m0.get("pt", frase_pt)

            mwld_list = MWLD_BY_WORD.get(w_low, [])
            if mwld_list:
                mw0 = mwld_list[0]
                if not frase_raw:
                    frase_raw = mw0.get("example_1") or mw0.get("example_2") or ""
                if not def_en:
                    def_en = mw0.get("definition_en") or ""
                if not pos:
                    pos = mw0.get("pos") or ""
                if not ipa:
                    ipa = mw0.get("ipa") or ""
                if not audio_url and mw0.get("audio_url"):
                    audio_url = mw0["audio_url"]
                    audio_type = "word_native"
                if fallback_subdeck == "01k" and mw0.get("subdeck"):
                    fallback_subdeck = mw0["subdeck"]

            clean_en = re.sub(r"<[^>]+>", "", frase_raw or "").strip()
            if not clean_en or len(clean_en.split()) < 3:
                return None

            if not frase_pt:
                tagged = tag_sentence_for_translation(frase_raw, w_display)
                cached_pt = TRANSLATIONS_CACHE.get(tagged) or TRANSLATIONS_CACHE.get(clean_en) or ""
                frase_pt = re.sub(r"<[^>]+>", "", cached_pt).strip()
            else:
                frase_pt = re.sub(r"<[^>]+>", "", frase_pt).strip()

            if not def_pt and def_en in TRANSLATIONS_CACHE:
                def_pt = TRANSLATIONS_CACHE[def_en]

            return {
                "id": f"imm_{w_low}_{len(tracks)}",
                "word": w_display,
                "ipa": ipa,
                "pos": pos or "term",
                "subdeck": fallback_subdeck,
                "status": ac_obj.get("status", "pending") if ac_obj else "pending",
                "en": clean_en,
                "pt": frase_pt or def_pt or "",
                "def_en": def_en,
                "audio_url": audio_url,
                "audio_type": audio_type
            }

        if source in ("gaps", "known", "all"):
            candidates = []
            for termo, t_data in vocab_map.items():
                w_disp = t_data.get("termo", termo)
                prio, idx, s_name = get_term_importance(termo)
                for ac in t_data.get("acepcoes", []):
                    st = ac.get("status", "")
                    if source == "gaps" and st not in ("desconhecido", "duvida", "em_estudo"):
                        continue
                    if source == "known" and st != "conhecido":
                        continue
                    candidates.append((0 if st in ("desconhecido", "duvida") else 1, prio, idx, termo, w_disp, ac, s_name))

            candidates.sort(key=lambda x: (x[0], x[1], x[2]))
            for _, _, _, termo, w_disp, ac, s_name in candidates:
                tr = resolve_track_for_word(termo, w_disp, ac, s_name)
                if tr and tr["en"].lower() not in seen_sentences:
                    seen_sentences.add(tr["en"].lower())
                    tracks.append(tr)
                    if len(tracks) >= limit:
                        break

        if len(tracks) < limit:
            deck_entries = MWLD_ENTRIES if subdeck_filter == "all" else MWLD_BY_SUBDECK.get(subdeck_filter, MWLD_ENTRIES[:200])
            for e in deck_entries:
                w_low = e["word"].lower().strip()
                if w_low in PURE_FUNCTION_WORDS:
                    continue
                ac_match = None
                if subdeck_filter.startswith("media:") and e.get("example_1"):
                    ac_match = {
                        "frase_i1": e.get("example_1", ""),
                        "definicao": e.get("definition_en", ""),
                        "pos": e.get("pos", "term"),
                        "ipa": e.get("ipa", ""),
                        "audio_url": e.get("audio_url", ""),
                        "status": e.get("status_snapshot", "pending"),
                    }
                elif w_low in vocab_map and vocab_map[w_low].get("acepcoes"):
                    ac_match = vocab_map[w_low]["acepcoes"][0]
                tr = resolve_track_for_word(w_low, e["word"], ac_match, e.get("subdeck", subdeck_filter))
                if tr and tr["en"].lower() not in seen_sentences:
                    seen_sentences.add(tr["en"].lower())
                    tracks.append(tr)
                    if len(tracks) >= limit:
                        break

        self.send_json({
            "success": True,
            "source": source,
            "subdeck": subdeck_filter,
            "total": len(tracks),
            "tracks": tracks
        })

    def handle_api_media_decks(self):
        decks_out = []
        with LOCK:
            for slug, deck in MEDIA_DECKS.items():
                live = media_miner.compute_live_deck_progress(deck, KNOWLEDGE_MAP)
                db_path = os.path.join(MEDIA_DECKS_DIR, f"{slug}.db")
                has_idx = os.path.exists(db_path)
                total_chaps = int(deck.get("total_chapters") or 0)
                if total_chaps <= 0:
                    m_ch = re.search(r"\((\d+)\s*cap", str(deck.get("chapter_label") or ""))
                    total_chaps = int(m_ch.group(1)) if m_ch else 1
                cur_chap = int(deck.get("current_chapter") or 1)
                decks_out.append({
                    "slug": slug,
                    "subdeck": deck.get("subdeck", f"media:{slug}"),
                    "title": deck.get("title", slug),
                    "chapter_label": deck.get("chapter_label", "Texto Completo"),
                    "media_type": deck.get("media_type", "text"),
                    "created_at": deck.get("created_at", ""),
                    "total_chapters": total_chaps,
                    "current_chapter": max(1, min(total_chaps, cur_chap)),
                    "has_sentence_index": has_idx,
                    "stats": deck.get("stats", {}),
                    "coverage_curve": deck.get("coverage_curve", []),
                    "top_words": deck.get("top_words", []),
                    "top_expressions": deck.get("top_expressions", []),
                    "live": live,
                })
        decks_out.sort(key=lambda d: d.get("created_at", ""), reverse=True)
        self.send_json({"success": True, "decks": decks_out})

    def handle_api_media_chapters(self, data):
        try:
            chapters, detected_type = media_miner.extract_media_chapters(
                text=data.get("text", ""),
                file_name=data.get("file_name", ""),
                file_b64=data.get("file_b64", ""),
            )
            summary = [
                {"index": c["index"], "title": c["title"], "word_count": c["word_count"]}
                for c in chapters
            ]
            self.send_json({"success": True, "media_type": detected_type, "chapters": summary})
        except Exception as exc:
            self.send_json({"success": False, "error": str(exc)}, 400)

    def handle_api_media_mine(self, data):
        try:
            title = (data.get("title") or "").strip()
            file_name = (data.get("file_name") or "").strip()
            if not title:
                title = os.path.splitext(os.path.basename(file_name))[0] if file_name else "Minha Midia"

            chapters, detected_type = media_miner.extract_media_chapters(
                text=data.get("text", ""),
                file_name=file_name,
                file_b64=data.get("file_b64", ""),
            )

            chap_sel = str(data.get("chapter_index", "all")).strip().lower()
            if chap_sel != "all" and chap_sel.isdigit():
                idx_num = int(chap_sel)
                chosen = [c for c in chapters if c["index"] == idx_num]
                if not chosen:
                    chosen = [chapters[0]]
                combined_text = chosen[0]["text"]
                chapter_label = chosen[0]["title"]
            else:
                combined_text = "\n\n".join(c["text"] for c in chapters)
                chapter_label = f"Obra Completa ({len(chapters)} cap.)" if len(chapters) > 1 else chapters[0]["title"]

            raw_mw = str(data.get("max_words", "auto95")).strip().lower()
            if raw_mw in ("auto95", "all"):
                max_words = raw_mw
            else:
                max_words = max(15, min(1500, int(raw_mw)))
            media_type = (data.get("media_type") or detected_type or "text").strip()

            with LOCK:
                deck = media_miner.mine_media_deck(
                    title=title,
                    text=combined_text,
                    media_type=media_type,
                    mwld_by_word=MWLD_BY_WORD,
                    structures_by_subdeck=STRUCTURES_BY_SUBDECK,
                    knowledge_map=KNOWLEDGE_MAP,
                    pure_function_words=PURE_FUNCTION_WORDS,
                    chapter_label=chapter_label,
                    max_words=max_words,
                )
                db_path = os.path.join(MEDIA_DECKS_DIR, f"{deck['slug']}.db")
                idx_stats = media_miner.build_chapter_sentence_index(db_path, chapters, MWLD_BY_WORD)
                prev_deck = MEDIA_DECKS.get(deck["slug"]) or {}
                total_chaps = max(1, idx_stats.get("total_chapters", len(chapters)))
                raw_cur = data.get("current_chapter") or prev_deck.get("current_chapter") or 1
                try:
                    cur_chap = max(1, min(total_chaps, int(raw_cur)))
                except Exception:
                    cur_chap = 1
                deck["total_chapters"] = total_chaps
                deck["current_chapter"] = cur_chap
                deck["indexed_sentences"] = idx_stats.get("indexed_sentences", 0)
                deck["has_sentence_index"] = True
                save_media_deck(deck)
                live = media_miner.compute_live_deck_progress(deck, KNOWLEDGE_MAP)

            self.send_json({
                "success": True,
                "deck": {
                    "slug": deck["slug"],
                    "subdeck": deck["subdeck"],
                    "title": deck["title"],
                    "chapter_label": deck["chapter_label"],
                    "media_type": deck["media_type"],
                    "created_at": deck["created_at"],
                    "total_chapters": deck["total_chapters"],
                    "current_chapter": deck["current_chapter"],
                    "has_sentence_index": True,
                    "stats": deck["stats"],
                    "coverage_curve": deck["coverage_curve"],
                    "top_words": deck["top_words"],
                    "top_expressions": deck["top_expressions"],
                    "live": live,
                },
            })
        except Exception as exc:
            self.send_json({"success": False, "error": str(exc)}, 400)

    def handle_api_media_progress(self, data):
        slug = (data.get("slug") or "").strip() if isinstance(data, dict) else ""
        if not slug or slug not in MEDIA_DECKS:
            self.send_json({"success": False, "error": "Obra não encontrada."}, 404)
            return
        with LOCK:
            deck = MEDIA_DECKS[slug]
            total_chaps = int(deck.get("total_chapters") or 0)
            if total_chaps <= 0:
                m_ch = re.search(r"\((\d+)\s*cap", str(deck.get("chapter_label") or ""))
                total_chaps = int(m_ch.group(1)) if m_ch else 1
                deck["total_chapters"] = total_chaps
            try:
                req_chap = int(data.get("current_chapter", 1))
            except Exception:
                req_chap = 1
            cur_chap = max(1, min(total_chaps, req_chap))
            deck["current_chapter"] = cur_chap
            save_media_deck(deck)
        self.send_json({
            "success": True,
            "slug": slug,
            "current_chapter": cur_chap,
            "total_chapters": total_chaps,
        })

    def handle_api_media_capture_word(self, data):
        if not isinstance(data, dict):
            self.send_json({"success": False, "error": "Payload inválido."}, 400)
            return
        slug = (data.get("slug") or "").strip()
        word_raw = (data.get("word") or "").strip()
        if not slug or slug not in MEDIA_DECKS:
            self.send_json({"success": False, "error": "Obra não encontrada."}, 404)
            return
        if not word_raw:
            self.send_json({"success": False, "error": "Informe a palavra encontrada na obra."}, 400)
            return

        save_to_vocab = bool(data.get("save_to_vocab", True))
        with LOCK:
            deck = MEDIA_DECKS[slug]
            total_chaps = int(deck.get("total_chapters") or 0)
            if total_chaps <= 0:
                m_ch = re.search(r"\((\d+)\s*cap", str(deck.get("chapter_label") or ""))
                total_chaps = int(m_ch.group(1)) if m_ch else 1
                deck["total_chapters"] = total_chaps
            if data.get("current_chapter") is not None:
                try:
                    deck["current_chapter"] = max(1, min(total_chaps, int(data.get("current_chapter"))))
                    save_media_deck(deck)
                except Exception:
                    pass
            max_chapter = max(1, int(deck.get("current_chapter") or 1))
            deck_title = deck.get("title", slug)
            subdeck_name = deck.get("subdeck", f"media:{slug}")

        w_low = word_raw.lower()
        lemma = media_miner.lemmatize_word(w_low, MWLD_BY_WORD)
        mw_list = MWLD_BY_WORD.get(w_low) or MWLD_BY_WORD.get(lemma) or []
        mw_first = mw_list[0] if mw_list else {}
        def_en = mw_first.get("definition_en", "")
        pos = mw_first.get("pos", "WORD")
        ipa = mw_first.get("ipa", "")
        def_pt = TRANSLATIONS_CACHE.get(def_en, "") if def_en else ""

        known_set, unknown_set = get_user_vocab_profile()
        db_path = os.path.join(MEDIA_DECKS_DIR, f"{slug}.db")
        has_index = os.path.exists(db_path)

        media_match = None
        if has_index:
            media_match = media_miner.find_spoiler_free_i1_sentence(
                db_path=db_path,
                target_word=w_low,
                max_chapter=max_chapter,
                known_set=known_set,
                unknown_set=unknown_set,
                evaluate_fn=evaluate_sentence_i1,
                mwld_by_word=MWLD_BY_WORD,
            )

        source = "media"
        chapter_idx = None
        chapter_title = ""
        is_strict_i1 = False
        sentence = ""

        if media_match:
            sentence = media_match["sentence"]
            chapter_idx = media_match["chapter_idx"]
            chapter_title = media_match["chapter_title"]
            is_strict_i1 = media_match["is_strict_i1"]
        else:
            source = "neutral_fallback"
            cand = find_ready_sentence_and_def(w_low)
            sentence = cand.get("frase", "") or mw_first.get("example_1", "")
            if not def_en and cand.get("def_en"):
                def_en = cand["def_en"]
            if sentence:
                _ec, _uk, is_strict_i1 = evaluate_sentence_i1(sentence, w_low, known_set, unknown_set)

        if save_to_vocab:
            now_iso = _now_iso()
            sentido_id = f"media_{slug}_{re.sub(r'[^a-z0-9]+', '_', w_low).strip('_')}"
            with LOCK:
                vocab_map = KNOWLEDGE_MAP.setdefault("mapa_vocabulario", {})
                entry = vocab_map.setdefault(w_low, {"termo": word_raw, "status_geral": "desconhecido", "acepcoes": []})
                entry["status_geral"] = "desconhecido"
                existing_ac = next((a for a in entry["acepcoes"] if a.get("sentido_id") == sentido_id), None)
                if existing_ac is not None:
                    existing_ac["status"] = "desconhecido"
                    if def_en:
                        existing_ac["definicao"] = def_en
                    if def_pt:
                        existing_ac["definicao_pt"] = def_pt
                    if sentence:
                        existing_ac["frase_i1"] = sentence
                        existing_ac["frase_exemplo"] = sentence
                    existing_ac["source_media"] = deck_title
                    existing_ac["source_chapter"] = chapter_idx
                    existing_ac["confirmado_em"] = now_iso
                else:
                    entry["acepcoes"].append({
                        "sentido_id": sentido_id,
                        "status": "desconhecido",
                        "pos": pos,
                        "ipa": ipa,
                        "subdeck": subdeck_name,
                        "definicao": def_en or f"Termo encontrado em {deck_title}",
                        "definicao_pt": def_pt,
                        "frase_i1": sentence,
                        "frase_exemplo": sentence,
                        "source_media": deck_title,
                        "source_chapter": chapter_idx,
                        "confirmado_em": now_iso,
                    })
                save_knowledge_map_memory()

        self.send_json({
            "success": True,
            "slug": slug,
            "word": word_raw,
            "pos": pos,
            "ipa": ipa,
            "definition_en": def_en,
            "definition_pt": def_pt,
            "sentence": sentence,
            "source": source,
            "chapter_idx": chapter_idx,
            "chapter_title": chapter_title,
            "max_chapter": max_chapter,
            "has_sentence_index": has_index,
            "is_strict_i1": is_strict_i1,
            "saved": save_to_vocab,
        })

    def handle_api_media_delete(self, data):
        slug = (data.get("slug") or "").strip()
        if not slug:
            self.send_json({"success": False, "error": "slug obrigatorio"}, 400)
            return
        removed = delete_media_deck(slug)
        self.send_json({"success": True, "removed": removed, "slug": slug})

    def handle_api_listening_queue_get(self):
        items = load_listening_queue()
        active_count = sum(1 for it in items if it.get("status", "active") == "active")
        mastered_count = sum(1 for it in items if it.get("status") == "mastered")
        self.send_json({
            "success": True,
            "items": items,
            "activeCount": active_count,
            "masteredCount": mastered_count,
        })

    def handle_api_listening_queue_upsert(self, data):
        item, err = upsert_listening_queue_item(data if isinstance(data, dict) else {})
        if err:
            self.send_json({"success": False, "error": err}, 400)
            return
        items = load_listening_queue()
        active_count = sum(1 for it in items if it.get("status", "active") == "active")
        mastered_count = sum(1 for it in items if it.get("status") == "mastered")
        self.send_json({
            "success": True,
            "item": item,
            "activeCount": active_count,
            "masteredCount": mastered_count,
        })

    def handle_api_listening_queue_attempt(self, data):
        item, err = record_listening_queue_attempt(data if isinstance(data, dict) else {})
        if err:
            code = 404 if err == "item_not_found" else 400
            self.send_json({"success": False, "error": err}, code)
            return
        self.send_json({"success": True, "item": item})

    def handle_api_listening_queue_status(self, data):
        result, err = update_listening_queue_status(data if isinstance(data, dict) else {})
        if err:
            code = 404 if err == "item_not_found" else 400
            self.send_json({"success": False, "error": err}, code)
            return
        items = load_listening_queue()
        active_count = sum(1 for it in items if it.get("status", "active") == "active")
        mastered_count = sum(1 for it in items if it.get("status") == "mastered")
        self.send_json({
            "success": True,
            **result,
            "activeCount": active_count,
            "masteredCount": mastered_count,
        })

    def handle_api_library_videos_get(self):
        items = load_library_videos()
        self.send_json({"success": True, "items": items})

    def handle_api_library_videos_save(self, data):
        item, err = upsert_library_video(data if isinstance(data, dict) else {})
        if err:
            self.send_json({"success": False, "error": err}, 400)
            return
        self.send_json({"success": True, "item": item, "items": load_library_videos()})

    def handle_api_library_videos_delete(self, data):
        vid = (data.get("videoId") or data.get("id") or "").strip() if isinstance(data, dict) else ""
        if not vid:
            self.send_json({"success": False, "error": "videoId obrigatorio"}, 400)
            return
        removed = delete_library_video(vid)
        self.send_json({"success": True, "removed": removed, "items": load_library_videos()})

    def handle_api_library_audios_get(self):
        self.send_json({"success": True, "items": load_library_audios()})

    def handle_api_library_media_upload(self, length):
        if length <= 0:
            self.send_json({"success": False, "error": "Conteudo vazio"}, 400)
            return
        raw_bytes = self.rfile.read(length)
        orig_name = urllib.parse.unquote(self.headers.get("X-Filename", "audio.mp3"))
        title = urllib.parse.unquote(self.headers.get("X-Title", ""))
        kind = (self.headers.get("X-Kind", "audio") or "audio").strip().lower()
        item, err = save_uploaded_library_media(raw_bytes, orig_name, title=title, kind=kind)
        if err:
            self.send_json({"success": False, "error": err}, 400)
            return
        self.send_json({"success": True, "item": item, "items": load_library_audios()})

    def handle_api_library_audios_segments(self, data):
        if not isinstance(data, dict):
            self.send_json({"success": False, "error": "payload invalido"}, 400)
            return
        item, err = update_library_audio_segments(data.get("id") or "", data.get("segments"))
        if err:
            code = 404 if err == "item_not_found" else 400
            self.send_json({"success": False, "error": err}, code)
            return
        self.send_json({"success": True, "item": item, "items": load_library_audios()})

    def handle_api_library_audios_delete(self, data):
        aid = (data.get("id") or "").strip() if isinstance(data, dict) else ""
        if not aid:
            self.send_json({"success": False, "error": "id obrigatorio"}, 400)
            return
        removed = delete_library_audio(aid)
        self.send_json({"success": True, "removed": removed, "items": load_library_audios()})

    def serve_library_media(self, path):
        filename = os.path.basename(urllib.parse.unquote(path[len("/library-media/"):]))
        filepath = os.path.join(LIBRARY_MEDIA_DIR, filename)
        if not os.path.exists(filepath):
            self.send_response(404)
            self.end_headers()
            return
        ext = os.path.splitext(filename)[1].lower()
        mime_map = {
            ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg",
            ".m4a": "audio/mp4", ".aac": "audio/aac", ".flac": "audio/flac",
            ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
        }
        ctype = mime_map.get(ext, "application/octet-stream")
        file_size = os.path.getsize(filepath)
        range_hdr = self.headers.get("Range")
        try:
            if range_hdr and range_hdr.startswith("bytes="):
                m = re.match(r"bytes=(\d*)-(\d*)", range_hdr)
                if m:
                    start = int(m.group(1)) if m.group(1) else 0
                    end = int(m.group(2)) if m.group(2) else (file_size - 1)
                    start = max(0, min(start, file_size - 1))
                    end = max(start, min(end, file_size - 1))
                    chunk_len = end - start + 1
                    with open(filepath, "rb") as f:
                        f.seek(start)
                        chunk = f.read(chunk_len)
                    self.send_response(206)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
            with open(filepath, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        except Exception:
            pass

    def handle_api_backup_export(self):
        bundle = {
            "version": 2,
            "exportedAt": _now_iso(),
            "knowledge_map": KNOWLEDGE_MAP,
            "listening_queue": load_listening_queue(),
            "library_videos": load_library_videos(),
            "library_audios_meta": load_library_audios(),
            "media_decks": list(MEDIA_DECKS.values()),
        }
        res = json.dumps(bundle, ensure_ascii=False, indent=2).encode("utf-8")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="lexis_backup_{stamp}.json"')
        self.send_header("Content-Length", str(len(res)))
        self.end_headers()
        self.wfile.write(res)

    def handle_api_backup_import(self, data):
        if not isinstance(data, dict):
            self.send_json({"success": False, "error": "Backup JSON invalido"}, 400)
            return
        km_in = data.get("knowledge_map")
        if isinstance(km_in, dict) and isinstance(km_in.get("mapa_vocabulario"), dict):
            with LOCK:
                target_vocab = KNOWLEDGE_MAP.setdefault("mapa_vocabulario", {})
                merge_vocabulary_maps(target_vocab, km_in["mapa_vocabulario"])
            save_knowledge_map_memory()
        elif isinstance(data.get("mapa_vocabulario"), dict):
            with LOCK:
                target_vocab = KNOWLEDGE_MAP.setdefault("mapa_vocabulario", {})
                merge_vocabulary_maps(target_vocab, data["mapa_vocabulario"])
            save_knowledge_map_memory()
        if isinstance(data.get("listening_queue"), list):
            for lq in data["listening_queue"]:
                if isinstance(lq, dict):
                    upsert_listening_queue_item(lq)
        if isinstance(data.get("library_videos"), list):
            for lv in data["library_videos"]:
                if isinstance(lv, dict):
                    upsert_library_video(lv)
        if isinstance(data.get("media_decks"), list):
            os.makedirs(MEDIA_DECKS_DIR, exist_ok=True)
            for md in data["media_decks"]:
                if isinstance(md, dict) and md.get("slug"):
                    slug = safe_deck_slug(md["slug"])
                    if slug and isinstance(md.get("entries", []), list):
                        md["slug"] = slug
                        md.setdefault("subdeck", f"media:{slug}")
                        with LOCK:
                            save_media_deck(md)
        self.send_json({
            "success": True,
            "message": "Backup completo restaurado e mesclado com sucesso!",
        })

    def handle_api_listening_inject_anki(self, data):
        en = (data.get("en") or "").strip() if isinstance(data, dict) else ""
        pt = (data.get("pt") or "").strip() if isinstance(data, dict) else ""
        source_title = (data.get("sourceTitle") or "Listening").strip() if isinstance(data, dict) else "Listening"
        if not en:
            self.send_json({"success": False, "error": "Trecho sem transcricao para enviar ao Anki."}, 400)
            return
        try:
            invoke_anki("version")
        except Exception:
            self.send_json({
                "success": False,
                "error": "Abra o Anki Desktop com AnkiConnect ativo para enviar o trecho direto ao baralho.",
            }, 200)
            return
        try:
            target_deck = "\U0001f1ec\U0001f1e7 Ingl\u00eas::\U0001f3a7 Listening"
            invoke_anki("createDeck", deck=target_deck)
            models = invoke_anki("modelNames") or []
            model_name = "Basic" if "Basic" in models else ("Básico" if "Básico" in models else (models[0] if models else "Basic"))
            field_names = invoke_anki("modelFieldNames", modelName=model_name) or ["Front", "Back"]
            f_front = field_names[0]
            f_back = field_names[1] if len(field_names) > 1 else field_names[0]
            back_html = f"<b>{en}</b>" + (f"<br><span style='opacity:0.8'>{pt}</span>" if pt else "") + f"<br><small style='opacity:0.65'>{source_title}</small>"
            note = {
                "deckName": target_deck,
                "modelName": model_name,
                "fields": {f_front: f"[Listening · {source_title}]<br>{en}", f_back: back_html},
                "options": {"allowDuplicate": False},
                "tags": ["lexis_listening"],
            }
            note_id = invoke_anki("addNote", note=note)
            self.send_json({"success": True, "noteId": note_id, "deck": target_deck})
        except Exception as e:
            self.send_json({"success": False, "error": str(e)}, 200)

    def handle_api_enrich_gaps(self, data):
        vocab_map = KNOWLEDGE_MAP.get("mapa_vocabulario", {})
        enriched_count = 0
        ready_count = 0
        waiting_count = 0

        for termo, t_data in vocab_map.items():
            for ac in t_data.get("acepcoes", []):
                if ac.get("status") in ("desconhecido", "duvida"):
                    frase = ac.get("frase_i1") or ac.get("frase_exemplo") or ""
                    def_en = ac.get("definicao") or ""

                    was_incomplete = (not is_valid_i1_sentence(frase, termo)) or (not is_valid_definition(def_en))
                    if was_incomplete:
                        cand = find_ready_sentence_and_def(termo)
                        changed = False
                        cand_frase = cand.get("frase", "")
                        if cand_frase and is_valid_i1_sentence(cand_frase, termo):
                            ac["frase_i1"] = cand_frase
                            frase = cand_frase
                            if cand.get("frase_pt"):
                                ac["frase_pt"] = cand["frase_pt"]
                            changed = True
                        if not is_valid_definition(def_en) and is_valid_definition(cand.get("def_en")):
                            ac["definicao"] = cand["def_en"]
                            def_en = cand["def_en"]
                            if cand.get("def_pt"):
                                ac["definicao_pt"] = cand["def_pt"]
                            changed = True
                        if cand.get("ipa") and not ac.get("ipa"):
                            ac["ipa"] = cand["ipa"]
                        if cand.get("audio_url") and not ac.get("audio_url"):
                            ac["audio_url"] = cand["audio_url"]
                        if cand.get("mairo_audio") and not ac.get("mairo_audio"):
                            ac["mairo_audio"] = cand["mairo_audio"]
                        if changed:
                            enriched_count += 1

                    if is_valid_i1_sentence(ac.get("frase_i1") or ac.get("frase_exemplo"), termo) and is_valid_definition(ac.get("definicao")):
                        ready_count += 1
                    else:
                        waiting_count += 1

        if enriched_count > 0:
            save_knowledge_map_memory()

        self.send_json({
            "success": True,
            "enriched_count": enriched_count,
            "ready_count": ready_count,
            "waiting_count": waiting_count,
            "message": f"{enriched_count} termos enriquecidos com frases e definições do acervo! ({ready_count} prontos para injeção, {waiting_count} aguardando)."
        })

    def handle_api_inject_anki(self, data):
        try:
            try:
                invoke_anki("version")
            except Exception as e_conn:
                print(f"❌ Erro ao conectar ao AnkiConnect: {e_conn}")
                self.send_json({
                    "success": False,
                    "error": "O Anki Desktop precisa estar aberto no computador com o AnkiConnect ativo!",
                    "message": "⚠️ O aplicativo do Anki Desktop não está aberto no computador. Abra o Anki para concluir a injeção."
                })
                return

            limit_raw = data.get("limit") if data else None
            limit = None
            if limit_raw and str(limit_raw).lower() != "all":
                try:
                    limit = int(limit_raw)
                except ValueError:
                    limit = None

            vocab_map = KNOWLEDGE_MAP.get("mapa_vocabulario", {})
            candidates = []

            for termo, t_data in vocab_map.items():
                for ac in t_data.get("acepcoes", []):
                    if ac.get("status") in ("desconhecido", "duvida") and not ac.get("card_id") and not ac.get("injetado_em"):
                        prio, idx, s = get_term_importance(termo)
                        candidates.append({
                            "termo": termo,
                            "termo_display": t_data.get("termo", termo),
                            "ac": ac,
                            "prio": prio,
                            "idx": idx,
                            "subdeck": s
                        })

            if not candidates:
                self.send_json({"success": True, "message": "Nenhum Gap novo pendente para injeção.", "injected": 0, "skipped_waiting": 0})
                return

            # Tenta auto-enriquecimento e separa somente quem tem frase i+1 autêntica e definição completa
            ready_items = []
            skipped_without_phrase = []

            for item in candidates:
                termo = item["termo"]
                ac = item["ac"]
                w_display = item["termo_display"]

                # Se já tiver card_id no ac mas não foi movido, conta como pronto
                existing_cid = ac.get("card_id")
                if existing_cid:
                    ready_items.append(item)
                    continue

                frase = ac.get("frase_i1") or ac.get("frase_exemplo") or ""
                def_en = ac.get("definicao") or ""

                if not is_valid_i1_sentence(frase, termo) or not is_valid_definition(def_en):
                    cand = find_ready_sentence_and_def(termo)
                    cand_frase = cand.get("frase", "")
                    if cand_frase and is_valid_i1_sentence(cand_frase, termo):
                        frase = cand_frase
                        ac["frase_i1"] = frase
                        if cand.get("frase_pt"): ac["frase_pt"] = cand["frase_pt"]
                    if not is_valid_definition(def_en) and is_valid_definition(cand.get("def_en")):
                        def_en = cand["def_en"]
                        ac["definicao"] = def_en
                        if cand.get("def_pt"): ac["definicao_pt"] = cand["def_pt"]
                    if cand.get("ipa") and not ac.get("ipa"): ac["ipa"] = cand["ipa"]
                    if cand.get("audio_url") and not ac.get("audio_url"): ac["audio_url"] = cand["audio_url"]
                    if cand.get("mairo_audio") and not ac.get("mairo_audio"): ac["mairo_audio"] = cand["mairo_audio"]

                if is_valid_i1_sentence(frase, termo) and is_valid_definition(def_en):
                    ready_items.append(item)
                else:
                    skipped_without_phrase.append(w_display)

            if not ready_items:
                self.send_json({
                    "success": True,
                    "message": "Nenhum Gap possui frase autêntica pronta ainda. Clique em 'Buscar Frases' primeiro.",
                    "injected": 0,
                    "skipped_waiting": len(skipped_without_phrase)
                })
                return

            # CRÍTICO: Ordenar rigorosamente pela IMPORTÂNCIA (Top 1.000 primeiro, maior frequência primeiro)
            ready_items.sort(key=lambda x: (x["prio"], x["idx"]))

            # Aplicar limite de injeção escolhido pelo usuário (ex: 5, 10, 20, ou all)
            if limit and limit > 0:
                selected_for_injection = ready_items[:limit]
            else:
                selected_for_injection = ready_items

            print(f"🚀 Iniciando injeção dos {len(selected_for_injection)} Gaps mais importantes no Anki (limite={limit})...")
            created_count = 0
            injected_words = []
            errors_list = []

            # Carregar palavras em foco já ativas no baralho principal '🎯 Meu Estudo Ativo'
            active_study_focus = {}
            try:
                active_cards = invoke_anki("findCards", query='"deck:🇬🇧 Inglês::🎯 Meu Estudo Ativo"')
                if active_cards:
                    active_info = invoke_anki("cardsInfo", cards=active_cards)
                    for c in active_info:
                        fw = extract_focus_word_from_fields(c.get("fields", {}))
                        if fw:
                            active_study_focus[fw.lower()] = c["cardId"]
            except Exception as e_act:
                print(f"⚠️ Aviso ao verificar cards em estudo ativo: {e_act}")

            for item in selected_for_injection:
                termo = item["termo"]
                w_display = item["termo_display"]
                ac = item["ac"]
                t_lower = termo.lower().strip()

                # 1. Se a palavra em foco já estiver ativa no baralho, evita qualquer duplicata da mesma palavra!
                if t_lower in active_study_focus:
                    existing_cid = active_study_focus[t_lower]
                    ac["card_id"] = existing_cid
                    ac["injetado_em"] = datetime.now().isoformat()
                    created_count += 1
                    injected_words.append(w_display)
                    print(f"  ✓ [{created_count}] '{w_display}' já possui carta ativa em Meu Estudo Ativo (CardId: {existing_cid}) - duplicata evitada.")
                    continue

                # 2. Se a acepção já estiver vinculada a uma carta existente, descongela e move
                existing_cid = ac.get("card_id")
                if existing_cid:
                    try:
                        invoke_anki("changeDeck", cards=[existing_cid], deck="🇬🇧 Inglês::🎯 Meu Estudo Ativo")
                        invoke_anki("unsuspend", cards=[existing_cid])
                        ac["injetado_em"] = datetime.now().isoformat()
                        created_count += 1
                        injected_words.append(w_display)
                        active_study_focus[t_lower] = existing_cid
                        print(f"  ✓ [{created_count}] Descongelado e movido '{w_display}' para Estudo Ativo (CardId: {existing_cid})")
                        continue
                    except Exception as e_mv:
                        print(f"  ⚠️ Tentativa de mover card {existing_cid} falhou, criando novo: {e_mv}")

                frase = ac.get("frase_i1") or ac.get("frase_exemplo") or ""
                def_en = ac.get("definicao") or ""

                mwld_match = None
                matches = MWLD_BY_WORD.get(termo.lower(), [])
                if matches:
                    mwld_match = matches[0]

                ipa = ac.get("ipa") or (mwld_match["ipa"] if mwld_match else "")
                audio_url = ac.get("audio_url") or (mwld_match["audio_url"] if mwld_match else "")
                mairo_audio = ac.get("mairo_audio")

                audio_tag = ""
                if mairo_audio:
                    audio_tag = f"[sound:{mairo_audio}]"
                elif audio_url:
                    audio_filename = f"mwld_{termo}_{int(time.time()*1000)%100000}.wav"
                    try:
                        invoke_anki("storeMediaFile", filename=audio_filename, url=audio_url)
                        audio_tag = f"[sound:{audio_filename}]"
                    except Exception as ea:
                        print(f"⚠️ Erro ao baixar áudio para {termo}: {ea}")

                def_pt = ac.get("definicao_pt") or translate_to_pt_sync(def_en)
                clean_frase = re.sub(r'<[^>]+>', '', frase)
                frase_pt = ac.get("frase_pt") or translate_to_pt_sync(clean_frase)

                pattern = re.compile(rf'\b({re.escape(w_display)})\b', re.IGNORECASE)
                if pattern.search(clean_frase):
                    front_text = pattern.sub(r'<b>\1</b>', clean_frase)
                else:
                    matched_chunk = False
                    if " " in w_display:
                        parts = w_display.split()
                        head = parts[0]
                        tail = r'\s+'.join(re.escape(p) for p in parts[1:])
                        head_forms = [re.escape(head), re.escape(head) + r's', re.escape(head) + r'ed', re.escape(head) + r'ing']
                        irr_forms = IRREGULAR_VERBS.get(head.lower(), [])
                        for f_irr in irr_forms:
                            head_forms.append(re.escape(f_irr))
                        chunk_regex = re.compile(rf'\b((?:{"|".join(head_forms)})(?:\s+[a-zA-Z0-9\'-]{{1,15}}){{0,2}}\s+{tail})\b', re.IGNORECASE)
                        if chunk_regex.search(clean_frase):
                            front_text = chunk_regex.sub(r'<b>\1</b>', clean_frase)
                            matched_chunk = True
                    if not matched_chunk:
                        front_text = f"<b>{clean_frase}</b>"

                if audio_tag:
                    anverso = f"{front_text}<br />{audio_tag}"
                else:
                    anverso = front_text

                ipa_str = f" /{ipa}/" if ipa else ""
                
                # Alerta Didático de Falso Cognato
                false_cog = FALSE_COGNATES.get(termo.lower(), "")
                false_cog_html = f"""<div style="margin: 10px 0; padding: 10px 14px; background: rgba(245, 158, 11, 0.15); border-left: 4px solid #f59e0b; border-radius: 6px; color: #fbbf24; font-size: 13px;"><b>⚠️ ATENÇÃO - FALSO AMIGO / COGNATO:</b><br />{false_cog}</div>""" if false_cog else ""
                
                # Contexto Temático
                theme = detect_sentence_theme(clean_frase, termo)
                theme_html = f"""<div style="font-size: 12px; color: #38bdf8; font-weight: 600; text-transform: uppercase; letter-spacing: 0.5px; margin-bottom: 8px;">Tema: {theme}</div>"""

                reverso = f"""<div><b>{w_display}{ipa_str}</b></div>
<div><b><br /></b></div>
{false_cog_html}
{theme_html}
<div><b>EN </b>({def_en}) <br /><br /></div>
<div><b>PT </b>({def_pt}).</div>
<div><br /></div>
<div><i>{frase_pt}</i></div>"""

                # 3. REGRA ESTRITA: Só permitir duplicatas quando a palavra em foco é OUTRA!
                same_focus_card = None
                diff_focus_found = False

                clean_query = clean_frase.replace('"', '').strip()
                words = clean_query.split()
                search_q = ' '.join(words[:6]) if len(words) > 6 else clean_query

                try:
                    existing_notes = invoke_anki("findNotes", query=f'"{search_q}"')
                    if existing_notes:
                        n_infos = invoke_anki("notesInfo", notes=existing_notes)
                        for n in n_infos:
                            fw = extract_focus_word_from_fields(n.get("fields", {}))
                            if fw and fw.lower() == t_lower:
                                if n.get("cards"):
                                    same_focus_card = n["cards"][0]
                                    break
                            elif fw:
                                diff_focus_found = True
                except Exception as e_chk:
                    print(f"⚠️ Erro ao checar duplicatas de '{w_display}': {e_chk}")

                # Se já existe nota com a MESMA palavra em foco, NUNCA duplica: reaproveita/descongela
                if same_focus_card:
                    try:
                        invoke_anki("changeDeck", cards=[same_focus_card], deck="🇬🇧 Inglês::🎯 Meu Estudo Ativo")
                        invoke_anki("unsuspend", cards=[same_focus_card])
                        ac["card_id"] = same_focus_card
                        ac["injetado_em"] = datetime.now().isoformat()
                        created_count += 1
                        injected_words.append(w_display)
                        active_study_focus[t_lower] = same_focus_card
                        print(f"  ✓ [{created_count}] Reaproveitado card existente de '{w_display}' (mesma palavra em foco, sem duplicar nota!) (CardId: {same_focus_card})")
                        continue
                    except Exception as e_reuse:
                        print(f"  ⚠️ Falha ao reaproveitar card {same_focus_card}: {e_reuse}")

                # Só permite duplicata no Anki quando a frase coincide mas a palavra em foco é OUTRA!
                allow_dup = bool(diff_focus_found)

                subdeck_tag = f"deck-{item.get('subdeck', '01k')}"
                note_payload = {
                    "deckName": "🇬🇧 Inglês::🎯 Meu Estudo Ativo",
                    "modelName": "Básico-fd486",
                    "fields": {
                        "Anverso": anverso,
                        "Reverso": reverso
                    },
                    "tags": ["mwld-prioritario", "i1-lexico", "triagem-rapida", subdeck_tag],
                    "options": {
                        "allowDuplicate": allow_dup,
                        "duplicateScope": "deck"
                    }
                }

                try:
                    res_add = invoke_anki("addNote", note=note_payload)
                    if res_add:
                        ac["card_id"] = res_add
                        ac["injetado_em"] = datetime.now().isoformat()
                        created_count += 1
                        injected_words.append(w_display)
                        active_study_focus[t_lower] = res_add
                        print(f"  ✓ [{created_count}] Injetado '{w_display}' no Estudo Ativo (NoteId: {res_add}, allowDuplicate={allow_dup})")
                except Exception as e_add:
                    err_str = str(e_add)
                    errors_list.append(f"{w_display}: {err_str}")
                    print(f"  ❌ Erro ao adicionar nota '{w_display}': {err_str}")

            save_knowledge_map_memory()

            sync_res = "ok"
            if created_count > 0:
                print("🔄 Sincronizando com o AnkiWeb via AnkiConnect...")
                try:
                    invoke_anki("sync")
                    print("✓ Sincronização com o AnkiWeb concluída!")
                except Exception as e_sync:
                    print(f"⚠️ Aviso ao sincronizar com AnkiWeb: {e_sync}")
                    sync_res = str(e_sync)

            if created_count > 0:
                top_str = ", ".join(injected_words[:8])
                if len(injected_words) > 8:
                    top_str += f" e mais {len(injected_words)-8}..."
                msg = f"🚀 {created_count} cartas mais importantes injetadas com sucesso no Anki ({top_str})!"
                if skipped_without_phrase:
                    msg += f" (Nota: {len(skipped_without_phrase)} outros termos continuam na fila aguardando frase i+1)."

                self.send_json({
                    "success": True,
                    "injected": created_count,
                    "injected_words": injected_words,
                    "skipped_waiting": len(skipped_without_phrase),
                    "skipped_terms": skipped_without_phrase,
                    "sync": sync_res,
                    "message": msg
                })
            else:
                err_detail = f": {errors_list[0]}" if errors_list else ""
                self.send_json({
                    "success": False,
                    "injected": 0,
                    "error": f"Nenhuma carta pôde ser injetada no Anki{err_detail}",
                    "message": f"⚠️ Nenhuma carta foi adicionada ao Anki{err_detail}. Verifique se o Anki Desktop está aberto no computador."
                })

        except Exception as e_main:
            print(f"❌ Erro geral em inject_anki: {e_main}")
            self.send_json({"error": str(e_main)}, 500)

def keep_alive_worker():
    """Mantém o servidor na nuvem (Google Cloud Run) acordado enviando um ping periódico."""
    cloud_url = os.environ.get("LEXIS_CLOUD_URL", "").strip() or os.environ.get("RENDER_EXTERNAL_URL", "").strip()
    if not cloud_url and os.environ.get("PORT"):
        cloud_url = DEFAULT_CLOUD_URL
    if not cloud_url:
        return

    url = cloud_url.rstrip("/") + "/api/status"
    time.sleep(60)
    while True:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "LexiSync-KeepAlive/1.0"})
            with urllib.request.urlopen(req, timeout=15.0) as res:
                _ = res.read()
        except Exception:
            pass
        time.sleep(540) # A cada 9 minutos

def load_media_decks():
    """Carrega decks de midia salvos em disco e registra em MWLD_BY_SUBDECK."""
    os.makedirs(MEDIA_DECKS_DIR, exist_ok=True)
    loaded = 0
    for fn in sorted(os.listdir(MEDIA_DECKS_DIR)):
        if not fn.endswith(".json"):
            continue
        fp = os.path.join(MEDIA_DECKS_DIR, fn)
        try:
            with open(fp, "r", encoding="utf-8") as f:
                deck = json.load(f)
            slug = safe_deck_slug(os.path.splitext(fn)[0])
            if not slug:
                print(f"Aviso: media deck com nome de arquivo invalido ignorado: {fn}")
                continue
            deck["slug"] = slug
            subdeck = deck.get("subdeck") or f"media:{slug}"
            MEDIA_DECKS[slug] = deck
            MWLD_BY_SUBDECK[subdeck] = deck.get("entries", [])
            loaded += 1
        except Exception as e:
            print(f"Aviso ao carregar media deck {fn}: {e}")
    if loaded:
        print(f"✓ {loaded} deck(s) de midia carregados de {MEDIA_DECKS_DIR}")


def save_media_deck(deck_obj):
    os.makedirs(MEDIA_DECKS_DIR, exist_ok=True)
    slug = safe_deck_slug(deck_obj.get("slug"))
    if not slug:
        raise ValueError("slug de deck invalido")
    deck_obj["slug"] = slug
    subdeck = deck_obj["subdeck"]
    fp = os.path.abspath(os.path.join(MEDIA_DECKS_DIR, f"{slug}.json"))
    root = os.path.abspath(MEDIA_DECKS_DIR)
    if os.path.commonpath([root, fp]) != root:
        raise ValueError("destino de deck fora de MEDIA_DECKS_DIR")
    MEDIA_DECKS[slug] = deck_obj
    MWLD_BY_SUBDECK[subdeck] = deck_obj.get("entries", [])
    _atomic_write_json(fp, deck_obj, indent=2)


def delete_media_deck(slug):
    safe_slug = re.sub(r"[^a-z0-9\-_]", "", slug.lower())
    removed = False
    with LOCK:
        deck = MEDIA_DECKS.pop(safe_slug, None)
        if deck:
            MWLD_BY_SUBDECK.pop(deck.get("subdeck", f"media:{safe_slug}"), None)
            removed = True
        fp = os.path.join(MEDIA_DECKS_DIR, f"{safe_slug}.json")
        if os.path.exists(fp):
            try:
                os.remove(fp)
                removed = True
            except Exception:
                pass
        db_fp = os.path.join(MEDIA_DECKS_DIR, f"{safe_slug}.db")
        if os.path.exists(db_fp):
            try:
                os.remove(db_fp)
            except Exception:
                pass
    return removed


def run_server():
    atexit.register(_final_flush)
    load_translations_cache()
    load_jev_cache()
    load_knowledge_map()
    index_mwld()
    index_structures()
    load_media_decks()
    load_mairo_sentences()
    load_count_settings()
    threading.Thread(target=get_unit_index, args=(COUNT_SETTINGS['count_mode'],), daemon=True).start()

    # Iniciar workers em background
    threading.Thread(target=translation_worker, daemon=True).start()
    threading.Thread(target=disk_saver_worker, daemon=True).start()
    threading.Thread(target=keep_alive_worker, daemon=True).start()

    local_ip = "127.0.0.1"
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
    except Exception:
        pass

    server_address = ("0.0.0.0", PORT)
    httpd = ThreadingHTTPServer(server_address, RequestHandler)
    print(f"\n=======================================================")
    print(f"🚀 Servidor LexiSync MWLD (TURBO) ativo e liberado na rede:")
    print(f"  💻 No Computador : http://127.0.0.1:{PORT}")
    print(f"  📱 No Celular    : http://{local_ip}:{PORT}")
    print(f"=======================================================\n")
    httpd.serve_forever()

if __name__ == "__main__":
    run_server()
