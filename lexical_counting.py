#!/usr/bin/env python3
"""
lexical_counting.py - Unidades de contagem lexical (Bauer & Nation, 1993).

Transforma o mesmo vocabulario conhecido em numeros diferentes conforme a unidade escolhida:

  lemma         talk, talked, talking = 1 (forma de dicionario)
  lemma_pos     run (verbo) e run (substantivo) = 2
  family        talk, talker, talkative = 1 (afixos ate o nivel configurado)
  types         talk, talks, talked, talking = 4 (formas flexionadas estimadas)
  lemma_chunks  lemas + phrasal verbs, idioms e collocations como itens proprios

Somente stdlib. Sem dependencias externas.
"""

import re
from collections import defaultdict

try:
    from media_miner import IRREGULAR_LEMMAS, lemmatize_word
except ImportError:  # pragma: no cover
    IRREGULAR_LEMMAS = {}

    def lemmatize_word(token, mwld_by_word):
        return (token or "").lower().strip()


DEFAULT_MODE = "lemma"
DEFAULT_FAMILY_LEVEL = 4
FAMILY_LEVELS = {
    3: "Nivel 3 - derivacoes transparentes (-ness, -less, -able, un-, re-)",
    4: "Nivel 4 - mais derivacoes comuns (-ment, -ion, -ity, in-, pre-) [padrao]",
    5: "Nivel 5 - derivacoes menos transparentes (-age, -ance, -ant)",
    6: "Nivel 6 - todas as heuristicas (-en, -ure)",
}

MODES = {
    "lemma": {
        "label": "Lema",
        "hint": "talk, talked, talking = 1",
        "unit_singular": "lema",
        "unit_plural": "lemas",
        "desc": "Forma de dicionario com todas as flexoes (plural, tempo verbal) contadas como uma unica palavra.",
    },
    "lemma_pos": {
        "label": "Lema + classe",
        "hint": "run (verbo) e run (subst.) = 2",
        "unit_singular": "lema-classe",
        "unit_plural": "lemas por classe",
        "desc": "Cada combinacao de lema e classe gramatical conta separadamente.",
    },
    "family": {
        "label": "Familia de palavras",
        "hint": "talk, talker, talkative = 1",
        "unit_singular": "familia",
        "unit_plural": "familias",
        "desc": "Lema mais derivacoes transparentes (afixos), conforme os niveis de Bauer e Nation.",
    },
    "types": {
        "label": "Formas (types)",
        "hint": "talk, talks, talked, talking = 4",
        "unit_singular": "forma",
        "unit_plural": "formas",
        "desc": "Cada forma grafica flexionada conta como uma palavra (estimada por regras de flexao).",
    },
    "lemma_chunks": {
        "label": "Lemas + chunks",
        "hint": "lemas + phrasal verbs, idioms, collocations",
        "unit_singular": "item",
        "unit_plural": "itens",
        "desc": "Lemas somados as unidades multipalavra como itens proprios.",
    },
}

POS_AWARE_MODES = frozenset({"lemma_pos", "types"})
STATE_RANK = {"conhecido": 4, "em_estudo": 3, "duvida": 2, "desconhecido": 1}


def normalize_pos(pos):
    p = (pos or "").lower()
    if "phrasal" in p or "idiom" in p or "collocation" in p:
        return "chunk"
    if "verb" in p:
        return "verb"
    if "noun" in p:
        return "noun"
    if "adj" in p:
        return "adjective"
    if "adv" in p:
        return "adverb"
    return "other"


def normalize_mode(mode):
    return mode if mode in MODES else DEFAULT_MODE


def normalize_family_level(level):
    try:
        lv = int(level)
    except (TypeError, ValueError):
        return DEFAULT_FAMILY_LEVEL
    return lv if lv in FAMILY_LEVELS else DEFAULT_FAMILY_LEVEL


def mode_meta(mode):
    m = MODES[normalize_mode(mode)]
    return {"mode": normalize_mode(mode), **m}


# ----------------------------------------------------------------------------
# Estado de uma palavra conhecida (regra parcial: basta uma acepcao conhecida)
# ----------------------------------------------------------------------------

def entry_state(td, pos=None):
    if not td:
        return None
    acs = td.get("acepcoes") or []
    sel = acs
    if pos and pos != "other":
        matched = [a for a in acs if normalize_pos(a.get("pos")) == pos]
        if matched:
            sel = matched
    states = [a.get("status") for a in sel if a.get("status") in STATE_RANK]
    if states:
        return max(states, key=STATE_RANK.get)
    sg = td.get("status_geral")
    return sg if sg in STATE_RANK else None


def has_injected(td):
    for a in (td or {}).get("acepcoes") or []:
        if a.get("card_id") or a.get("injetado_em"):
            return True
    return False


# ----------------------------------------------------------------------------
# Familias de palavras: tabelas de afixos (nivel Bauer & Nation)
# ----------------------------------------------------------------------------

# (sufixo, nivel, tamanho minimo da base, [(letras removidas, letras adicionadas)])
SUFFIX_RULES = [
    ("ness", 3, 3, [(4, ""), (5, "y")]),
    ("less", 3, 3, [(4, "")]),
    ("ful", 3, 3, [(3, ""), (4, "y")]),
    ("ly", 3, 3, [(2, ""), (3, "y"), (1, "e"), (4, "")]),
    ("able", 3, 3, [(4, ""), (4, "e"), (5, "y")]),
    ("ible", 3, 3, [(4, ""), (4, "e")]),
    ("er", 3, 3, [(2, ""), (1, ""), (3, "y")]),
    ("ish", 3, 3, [(3, ""), (3, "e")]),
    ("y", 3, 4, [(1, ""), (1, "e")]),
    ("th", 3, 4, [(2, "")]),
    ("ment", 4, 3, [(4, "")]),
    ("al", 4, 4, [(2, ""), (2, "e")]),
    ("ation", 4, 3, [(5, ""), (5, "e")]),
    ("ion", 4, 4, [(3, ""), (3, "e")]),
    ("ity", 4, 3, [(3, ""), (3, "e")]),
    ("ize", 4, 3, [(3, ""), (3, "e")]),
    ("ise", 4, 3, [(3, ""), (3, "e")]),
    ("ist", 4, 3, [(3, ""), (3, "e")]),
    ("ism", 4, 3, [(3, ""), (3, "e")]),
    ("ous", 4, 3, [(3, ""), (3, "e")]),
    ("ive", 4, 4, [(3, ""), (3, "e")]),
    ("ic", 4, 4, [(2, ""), (2, "y")]),
    ("or", 4, 4, [(2, ""), (2, "e")]),
    ("ship", 4, 3, [(4, "")]),
    ("hood", 4, 3, [(4, "")]),
    ("ify", 4, 3, [(3, ""), (3, "y")]),
    ("age", 5, 4, [(3, ""), (3, "e")]),
    ("ance", 5, 4, [(4, ""), (4, "e")]),
    ("ence", 5, 4, [(4, ""), (4, "e")]),
    ("ant", 5, 4, [(3, ""), (3, "e")]),
    ("ent", 5, 4, [(3, ""), (3, "e")]),
    ("ee", 5, 4, [(2, ""), (2, "e")]),
    ("dom", 5, 3, [(3, "")]),
    ("ery", 5, 4, [(3, ""), (2, "")]),
    ("en", 6, 4, [(2, ""), (2, "e")]),
    ("ure", 6, 4, [(3, ""), (3, "e")]),
]

# (prefixo, nivel, tamanho minimo da base)
PREFIX_RULES = [
    ("un", 3, 3), ("non", 3, 3), ("re", 3, 5), ("dis", 3, 4), ("mis", 3, 4),
    ("over", 3, 4), ("under", 3, 4), ("out", 3, 4),
    ("in", 4, 5), ("im", 4, 5), ("il", 4, 5), ("ir", 4, 5), ("pre", 4, 5),
    ("anti", 4, 4), ("semi", 4, 4), ("inter", 4, 5), ("sub", 4, 5),
    ("super", 4, 4), ("de", 4, 5), ("post", 4, 4), ("counter", 4, 4), ("co", 4, 5),
    ("fore", 5, 4),
]
SHORT_AMBIGUOUS_PREFIXES = frozenset({"re", "in", "im", "il", "ir", "de", "dis", "co", "sub"})
RISKY_SHORT_SUFFIXES = frozenset({"er", "y", "or", "al", "ion", "ic", "th", "en"})

# Classe gramatical exigida da base (evita falsas familias: final/fine, relate/late, station/state)
SUFFIX_BASE_POS = {
    "ness": {"adjective"}, "less": {"noun", "verb"}, "ful": {"noun", "verb"}, "ly": {"adjective"},
    "able": {"verb"}, "ible": {"verb"}, "er": {"verb", "noun", "adjective"}, "ish": {"noun", "adjective"},
    "y": {"noun", "verb"}, "th": {"verb", "adjective"}, "ment": {"verb"}, "al": {"noun", "verb"},
    "ation": {"verb"}, "ion": {"verb"}, "ity": {"adjective"}, "ize": {"noun", "adjective"},
    "ise": {"noun", "adjective"}, "ist": {"noun", "adjective"}, "ism": {"noun", "adjective"},
    "ous": {"noun"}, "ive": {"verb"}, "ic": {"noun"}, "or": {"verb"}, "ship": {"noun"},
    "hood": {"noun"}, "ify": {"noun", "adjective"}, "age": {"verb"}, "ance": {"verb"},
    "ence": {"verb"}, "ant": {"verb"}, "ent": {"verb"}, "ee": {"verb"}, "dom": {"noun", "adjective"},
    "ery": {"noun", "verb"}, "en": {"adjective", "noun"}, "ure": {"verb"},
}
PREFIX_BASE_POS = {
    "un": {"adjective", "verb"}, "non": {"noun", "adjective"}, "re": {"verb"},
    "dis": {"verb", "adjective", "noun"}, "mis": {"verb", "noun"},
    "over": {"verb", "adjective", "noun"}, "under": {"verb", "adjective", "noun"},
    "out": {"verb", "adjective", "noun"}, "in": {"adjective", "noun"}, "im": {"adjective", "noun"},
    "il": {"adjective", "noun"}, "ir": {"adjective", "noun"}, "pre": {"verb", "noun", "adjective"},
    "anti": {"noun", "adjective"}, "inter": {"noun", "verb", "adjective"}, "sub": {"noun", "verb"},
    "de": {"verb"}, "co": {"verb", "noun"}, "fore": {"verb", "noun"},
}

# Pares formalmente parecidos mas sem relacao de familia (derivada, base)
FALSE_FAMILY_PAIRS = frozenset({
    ("corner", "corn"), ("number", "numb"), ("butter", "butt"), ("matter", "mat"),
    ("hammer", "ham"), ("paper", "pap"), ("letter", "let"), ("dinner", "din"),
    ("summer", "sum"), ("winter", "win"), ("tower", "tow"), ("power", "pow"),
    ("flower", "flow"), ("shower", "show"), ("answer", "answ"), ("water", "wat"),
    ("under", "und"), ("return", "turn"), ("remember", "member"), ("indeed", "deed"),
    ("detail", "tail"), ("defend", "fend"), ("delight", "light"), ("deliver", "liver"),
    ("depart", "part"), ("income", "come"), ("insight", "sight"), ("interest", "rest"),
    ("increase", "crease"), ("inside", "side"), ("reason", "reas"), ("really", "real"),
    ("manner", "man"), ("monster", "monst"), ("finger", "fing"), ("ever", "ev"),
    ("bother", "both"), ("order", "ord"), ("border", "bord"), ("cover", "cov"),
    ("never", "nev"), ("other", "oth"), ("silver", "silv"), ("sweater", "sweat"),
    ("planet", "plan"), ("pretend", "tend"), ("prefer", "fer"), ("delay", "lay"),
    ("destroy", "stroy"), ("police", "pol"), ("coffee", "coff"), ("station", "state"), ("nation", "nate"),
    ("potato", "pot"), ("ration", "rate"), ("mention", "mente"), ("lotion", "lot"),
    ("motion", "mote"), ("section", "sect"),
    ("beer", "bee"), ("better", "bet"), ("disease", "ease"),
})


def _undouble(base):
    if len(base) >= 3 and base[-1] == base[-2] and base[-1] not in "aeiou":
        return base[:-1]
    return None


# ----------------------------------------------------------------------------
# Flexoes: estimativa de formas (types)
# ----------------------------------------------------------------------------

_INV_IRREGULAR = defaultdict(set)
for _form, _lem in IRREGULAR_LEMMAS.items():
    _INV_IRREGULAR[_lem].add(_form)

_CVC_SHORT = re.compile(r"^[^aeiou]*[aeiou][^aeiouwxy]$")
_CONS_Y = re.compile(r"[^aeiou]y$")


def _third_person(l):
    if _CONS_Y.search(l):
        return l[:-1] + "ies"
    if l.endswith(("s", "x", "z", "ch", "sh", "o")):
        return l + "es"
    return l + "s"


def _ing_form(l):
    if l.endswith("ie"):
        return l[:-2] + "ying"
    if l.endswith("e") and not l.endswith(("ee", "oe", "ye")):
        return l[:-1] + "ing"
    if _CVC_SHORT.match(l):
        return l + l[-1] + "ing"
    return l + "ing"


def _ed_form(l):
    if l.endswith("e"):
        return l + "d"
    if _CONS_Y.search(l):
        return l[:-1] + "ied"
    if _CVC_SHORT.match(l):
        return l + l[-1] + "ed"
    return l + "ed"


def inflected_forms(lemma, pos):
    """Conjunto estimado de formas graficas de um lema para a classe indicada."""
    l = (lemma or "").lower().strip()
    if not l or " " in l:
        return {l} if l else set()
    p = normalize_pos(pos)
    forms = {l}
    irregular = _INV_IRREGULAR.get(l, set())
    forms |= irregular
    if p == "verb":
        forms.add(_third_person(l))
        forms.add(_ing_form(l))
        if not irregular:
            forms.add(_ed_form(l))
    elif p == "noun":
        if not irregular:
            forms.add(_third_person(l))
    elif p == "adjective":
        short = len(l) <= 6 and not re.search(r"(ful|ous|ive|al|ic|less|ble|ing|ed|ly)$", l)
        if short and not irregular:
            base = l[:-1] if l.endswith("e") else l
            if _CVC_SHORT.match(l):
                base = l + l[-1]
            forms.add(base + "er")
            forms.add(base + "est")
    return forms


# ----------------------------------------------------------------------------
# Resolver de unidades
# ----------------------------------------------------------------------------

class UnitResolver:
    def __init__(self, dict_words, band_rank=None, family_level=DEFAULT_FAMILY_LEVEL, splits=(), word_pos=None):
        self.dict_words = set(dict_words)
        self.word_pos = word_pos or {}
        self.band_rank = band_rank or {}
        self.family_level = normalize_family_level(family_level)
        self.splits = {str(s).lower().strip() for s in (splits or ())}
        self._lemma_cache = {}
        self._forms_cache = {}
        self._links_full = None
        self._root = None

    # -- lema -----------------------------------------------------------------
    def lemma(self, word):
        w = (word or "").lower().strip()
        cached = self._lemma_cache.get(w)
        if cached is not None:
            return cached
        if " " in w or w in self.dict_words:
            lem = w
        else:
            lem = lemmatize_word(w, self.dict_words) or w
        self._lemma_cache[w] = lem
        return lem

    # -- familia --------------------------------------------------------------
    def _rank(self, w):
        return self.band_rank.get(w, 99)

    def _candidates(self, w):
        out = []
        if not w.isalpha() or len(w) < 4:
            return out
        r_w = self._rank(w)

        def accept(base, affix, level, kind, min_base):
            if base == w or len(base) < min_base or base not in self.dict_words:
                return
            need = (SUFFIX_BASE_POS if kind == "suffix" else PREFIX_BASE_POS).get(affix.strip("-"))
            have = self.word_pos.get(base)
            if need and have and not (need & have):
                return
            if (w, base) in FALSE_FAMILY_PAIRS:
                return
            r_b = self._rank(base)
            if r_b - r_w >= 4:
                return
            out.append({
                "derived": w, "base": base, "affix": affix, "level": level, "kind": kind,
                "rank_gap": r_b - r_w,
            })

        for suffix, level, min_base, transforms in SUFFIX_RULES:
            if level > self.family_level or not w.endswith(suffix):
                continue
            for strip, add in transforms:
                stem = w[: len(w) - strip]
                if not stem:
                    continue
                if add and len(stem) < 4:
                    continue
                base = stem + add
                accept(base, "-" + suffix, level, "suffix", min_base)
                if not add:
                    undoubled = _undouble(base)
                    if undoubled:
                        accept(undoubled, "-" + suffix, level, "suffix", min_base)
        for prefix, level, min_base in PREFIX_RULES:
            if level > self.family_level or not w.startswith(prefix):
                continue
            accept(w[len(prefix):], prefix + "-", level, "prefix", min_base)
        return out

    def _build_family(self):
        links = {}
        for w in self.dict_words:
            cands = self._candidates(w)
            if not cands:
                continue
            cands.sort(key=lambda c: (c["level"], self._rank(c["base"]), len(c["base"])))
            best = cands[0]
            reasons = []
            if best["level"] >= 5:
                reasons.append("afixo menos transparente (nivel %d)" % best["level"])
            if len(best["base"]) <= 4:
                reasons.append("raiz curta (%d letras)" % len(best["base"]))
            if best["rank_gap"] >= 2:
                reasons.append("raiz bem mais rara que a derivada")
            if best["kind"] == "prefix" and best["affix"][:-1] in SHORT_AMBIGUOUS_PREFIXES and len(best["base"]) <= 5:
                reasons.append("prefixo curto ambiguo")
            if best["kind"] == "suffix" and best["affix"][1:] in RISKY_SHORT_SUFFIXES and len(best["base"]) <= 4:
                reasons.append("sufixo ambiguo com raiz curta")
            best["reasons"] = reasons
            links[w] = best
        self._links_full = links
        root = {}
        for w in links:
            cur, hops, seen = w, 0, {w}
            while cur in links and cur not in self.splits and hops < 5:
                nxt = links[cur]["base"]
                if nxt in seen:
                    break
                seen.add(nxt)
                cur = nxt
                hops += 1
            root[w] = cur
        self._root = root

    def family_key(self, lemma):
        if self._root is None:
            self._build_family()
        return self._root.get(lemma, lemma)

    def family_review(self, user_words=(), limit=60):
        if self._root is None:
            self._build_family()
        user = {str(u).lower() for u in user_words}
        rows = []
        for w, link in self._links_full.items():
            if not link["reasons"]:
                continue
            touched = w in user or link["base"] in user
            rows.append({
                "derived": w,
                "base": link["base"],
                "affix": link["affix"],
                "level": link["level"],
                "reasons": link["reasons"],
                "touched": touched,
                "split": w in self.splits,
                "derived_band": self._rank(w),
                "base_band": self._rank(link["base"]),
            })
        rows.sort(key=lambda r: (not r["touched"], not r["split"], len(r["reasons"]) * -1, r["derived"]))
        return rows[: max(1, int(limit))]

    def family_size(self, key):
        if self._root is None:
            self._build_family()
        return 1 + sum(1 for r in self._root.values() if r == key)

    # -- formas ---------------------------------------------------------------
    def forms(self, lemma, pos):
        k = (lemma, normalize_pos(pos))
        cached = self._forms_cache.get(k)
        if cached is None:
            cached = tuple(sorted(inflected_forms(lemma, pos)))
            self._forms_cache[k] = cached
        return cached

    # -- API principal --------------------------------------------------------
    def unit_keys(self, word, pos, mode):
        w = (word or "").lower().strip()
        if not w:
            return []
        if " " in w:
            return [w]
        mode = normalize_mode(mode)
        lem = self.lemma(w)
        if mode in ("lemma", "lemma_chunks"):
            return [lem]
        if mode == "lemma_pos":
            return ["%s|%s" % (lem, normalize_pos(pos))]
        if mode == "family":
            return [self.family_key(lem)]
        return list(self.forms(lem, pos))


# ----------------------------------------------------------------------------
# Indice de unidades por faixa (particao: cada unidade pertence a 1a faixa em que aparece)
# ----------------------------------------------------------------------------

class UnitIndex:
    def __init__(self, mode):
        self.mode = mode
        self.band_units = {}
        self.members = defaultdict(set)

    def total_units(self):
        return sum(len(v) for v in self.band_units.values())


def build_unit_index(bands, mode, resolver, skip_fn):
    """bands: lista ordenada de (nome, entradas). skip_fn(word, pos) -> True para ignorar."""
    mode = normalize_mode(mode)
    idx = UnitIndex(mode)
    first_band = {}
    pos_aware = mode in POS_AWARE_MODES
    for band, entries in bands:
        for e in entries:
            w = (e.get("word") or "").lower().strip()
            pos = e.get("pos", "")
            if not w or skip_fn(w, pos):
                continue
            keys = resolver.unit_keys(w, pos, mode)
            member = (w, normalize_pos(pos) if pos_aware else None)
            for k in keys:
                if k not in first_band:
                    first_band[k] = band
                    idx.band_units.setdefault(band, []).append(k)
                idx.members[k].add(member)
    return idx


def count_band(idx, band, vocab_map):
    res = {"total": 0, "known": 0, "in_study": 0, "doubts": 0, "gaps": 0, "injected": 0}
    for k in idx.band_units.get(band, []):
        res["total"] += 1
        best = 0
        inj = False
        for (w, pos) in idx.members[k]:
            td = vocab_map.get(w)
            if not td:
                continue
            r = STATE_RANK.get(entry_state(td, pos), 0)
            if r > best:
                best = r
            if not inj and has_injected(td):
                inj = True
        if best == 4:
            res["known"] += 1
        elif best == 3:
            res["in_study"] += 1
        elif best == 2:
            res["doubts"] += 1
        elif best == 1:
            res["gaps"] += 1
        if inj:
            res["injected"] += 1
    return res


def user_unit_totals(vocab_map, mode, resolver, term_flags=None):
    """Totais de unidades do vocabulario do usuario no modo escolhido.

    term_flags: {termo: (injetado, pronto_i1)} opcional para o funil.
    """
    mode = normalize_mode(mode)
    pos_aware = mode in POS_AWARE_MODES
    term_flags = term_flags or {}
    units = {}
    for termo, td in vocab_map.items():
        t = (termo or "").lower().strip()
        if not t:
            continue
        is_chunk = " " in t
        if is_chunk and mode != "lemma_chunks":
            continue
        acs = td.get("acepcoes") or []
        if pos_aware and not is_chunk:
            pos_set = {normalize_pos(a.get("pos")) for a in acs} or {None}
        else:
            pos_set = {None}
        inj, ready = term_flags.get(termo, (False, False))
        for pos in pos_set:
            st = entry_state(td, pos if pos_aware else None)
            if st is None:
                continue
            rank = STATE_RANK[st]
            keys = [t] if is_chunk else resolver.unit_keys(t, pos, mode)
            for k in keys:
                cur = units.get(k)
                if cur is None:
                    units[k] = [rank, inj, ready]
                else:
                    if rank > cur[0]:
                        cur[0] = rank
                    cur[1] = cur[1] or inj
                    cur[2] = cur[2] or ready
    out = {"known": 0, "in_study": 0, "doubts": 0, "gaps": 0, "evaluated": 0, "injected": 0, "ready": 0}
    for rank, inj, ready in units.values():
        out["evaluated"] += 1
        if rank == 4:
            out["known"] += 1
        elif rank == 3:
            out["in_study"] += 1
        elif rank == 2:
            out["doubts"] += 1
        else:
            out["gaps"] += 1
        if inj:
            out["injected"] += 1
        elif ready and rank in (1, 2):
            out["ready"] += 1
    return out
