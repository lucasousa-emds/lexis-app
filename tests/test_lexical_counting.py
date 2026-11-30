import json
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

with pytest.MonkeyPatch.context() as imports:
    imports.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    import lexical_counting as lc
    import vocab_review_server as backend


VERB_FORMS = ("talk", "talks", "talked", "talking")
CHUNK = ("give up", "phrasal verb")


def entries(pairs):
    return [{"word": word, "pos": pos} for word, pos in pairs]


def known_vocab(pairs):
    vocab = {}
    for word, pos in pairs:
        term = vocab.setdefault(word, {"status_geral": "conhecido", "acepcoes": []})
        term["acepcoes"].append({"pos": pos, "status": "conhecido"})
    return vocab


@pytest.mark.parametrize(
    "mode,headwords,pairs,keys",
    [
        ("lemma", {"talk"}, [(w, "verb") for w in VERB_FORMS], {"talk"}),
        ("lemma_pos", {"run"}, [("run", "verb"), ("run", "noun")], {"run|verb", "run|noun"}),
        ("family", {"happy", "unhappy", "happiness"},
         [("happy", "adjective"), ("unhappy", "adjective"), ("happiness", "noun")],
         {"happy"}),
        ("types", {"talk"}, [(w, "verb") for w in VERB_FORMS], set(VERB_FORMS)),
        ("lemma_chunks", {"talk"}, [(w, "verb") for w in VERB_FORMS], {"talk", "give up"}),
    ],
)
def test_counting_modes(mode, headwords, pairs, keys):
    resolver = lc.UnitResolver(headwords)
    selected = pairs + [CHUNK] if mode == "lemma_chunks" else pairs
    assert {key for word, pos in selected for key in resolver.unit_keys(word, pos, mode)} == keys
    index = lc.build_unit_index(
        [("01k", entries(selected)), ("02k", entries(selected))],
        mode, resolver, lambda word, pos: False,
    )
    assert set(index.band_units["01k"]) == keys
    assert index.total_units() == len(keys)
    vocab = known_vocab(pairs + [CHUNK])
    counts = lc.count_band(index, "01k", vocab)
    assert counts == dict(total=len(keys), known=len(keys), in_study=0, doubts=0, gaps=0, injected=0)
    assert lc.count_band(index, "02k", vocab)["total"] == 0
    totals = lc.user_unit_totals(vocab, mode, resolver)
    assert totals["known"] == totals["evaluated"] == len(keys)


@pytest.mark.parametrize("splits", [(), ("fearless",)])
def test_family_review_and_split(splits):
    resolver = lc.UnitResolver({"fear", "fearless"}, splits=splits)
    row, = resolver.family_review(user_words=["fear"])
    assert (row["derived"], row["base"], row["affix"]) == ("fearless", "fear", "-less")
    assert row["touched"] and row["reasons"]
    assert row["split"] is bool(splits)
    assert resolver.unit_keys("fearless", "adjective", "family") == [
        "fearless" if splits else "fear"
    ]


@pytest.mark.parametrize("derived,base", [("beer", "bee"), ("better", "bet"), ("disease", "ease")])
def test_false_family_pairs(derived, base):
    assert (derived, base) in lc.FALSE_FAMILY_PAIRS
    resolver = lc.UnitResolver({derived, base}, family_level=6)
    assert resolver.family_key(derived) == derived


@pytest.fixture
def api(monkeypatch, tmp_path):
    settings = tmp_path / "lexis_settings.json"
    words = [("talk", "verb"), ("fear", "noun"), ("fearless", "adjective")]
    monkeypatch.setattr(backend, "COUNT_SETTINGS_FILE", str(settings))
    monkeypatch.setattr(backend, "COUNT_SETTINGS", {
        "count_mode": lc.DEFAULT_MODE, "family_level": lc.DEFAULT_FAMILY_LEVEL, "family_splits": [],
    })
    monkeypatch.setattr(backend, "_COUNT_RESOLVERS", {})
    monkeypatch.setattr(backend, "_COUNT_INDEXES", {})
    monkeypatch.setattr(backend, "MWLD_BY_SUBDECK", {
        "01k": entries(words), "pv-top150": entries([CHUNK]),
    })
    monkeypatch.setattr(backend, "MWLD_ENTRIES", entries(words + [CHUNK]))
    monkeypatch.setattr(backend, "KNOWLEDGE_MAP", {"mapa_vocabulario": known_vocab(words + [CHUNK])})
    monkeypatch.setattr(backend, "load_listening_queue", lambda: [])
    monkeypatch.setattr(backend, "load_library_videos", lambda: [])

    with ThreadingHTTPServer(("127.0.0.1", 0), backend.RequestHandler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()

        def request(path, data=None, status=200):
            body = json.dumps(data).encode("utf-8") if data is not None else None
            req = Request(f"http://127.0.0.1:{server.server_port}/api/{path}", data=body,
                          headers={"Content-Type": "application/json"})
            try:
                response = urlopen(req, timeout=5)
            except HTTPError as error:
                response = error
            with response:
                assert response.code == status
                payload = json.load(response)
            assert payload["success"] is (status == 200)
            return payload

        try:
            yield request, settings
        finally:
            server.shutdown()
            worker.join()


def test_count_mode_http(api):
    request, settings = api
    initial = request("count-mode")
    assert initial["mode"] == lc.DEFAULT_MODE
    assert initial["family_level"] == lc.DEFAULT_FAMILY_LEVEL
    assert {mode["id"] for mode in initial["modes"]} == set(lc.MODES)
    updated = request("count-mode", {"mode": "lemma_chunks", "family_level": 5})
    assert updated == request("count-mode")
    assert (updated["mode"], updated["family_level"]) == ("lemma_chunks", 5)
    for invalid in ({"mode": "bogus"}, {"family_level": 99}):
        assert request("count-mode", invalid, status=400)["error"]
    assert request("count-mode") == updated
    assert json.loads(settings.read_text(encoding="utf-8")) == {
        "count_mode": "lemma_chunks", "family_level": 5, "family_splits": [],
    }


def test_family_override_and_analytics_http(api):
    request, settings = api
    request("count-mode", {"mode": "family"})

    def check_family(split):
        review = request("family-review?limit=1")
        assert review["family_level"] == lc.DEFAULT_FAMILY_LEVEL
        row, = review["rows"]
        assert (row["derived"], row["base"], row["touched"], row["split"]) == (
            "fearless", "fear", True, split,
        )
        analytics = request("analytics")
        assert analytics["count_mode"] == {**lc.mode_meta("family"), "family_level": lc.DEFAULT_FAMILY_LEVEL}
        comparison = analytics["lexical_comparison"]
        expected = {"lemma": 3, "lemma_pos": 3, "family": 3 if split else 2,
                    "types": 7, "lemma_chunks": 4}
        assert len(comparison) == len(expected)
        assert {row["mode"]: row["total"] for row in comparison} == expected
        assert all(row["known"] == row["total"] and row["percent"] == 100.0 for row in comparison)
        assert [row["mode"] for row in comparison if row["selected"]] == ["family"]

    check_family(False)
    for action, splits in (("split", ["fearless"]), ("restore", [])):
        assert request("family-override", {"derived": "fearless", "action": action})["family_splits"] == splits
        assert json.loads(settings.read_text(encoding="utf-8"))["family_splits"] == splits
        check_family(bool(splits))
