"""Condition normalisation: free text -> checklist vocabulary (SPEC §5, §11 and rule revision v1.1, §12).

Principle (v1.1): **Safe requires an explicit, un-negated, unqualified safe statement.** Hazard cues
are taken at face value; anything that weakens a safe statement downgrades it to "uncertain"
(Verification Required), never the other way round.

Order of evaluation:

0. inadequate cover materials (``override_hazard_phrases``, rules v1.2/v1.3): matched in normalised form
   (case, spaces, hyphens, plural s/es ignored) in the observed condition or the note; a hit counts when it
   is in cover context (a ``cover_context`` word within 4 words, or anywhere in a Chinese text) or the record
   states no other condition -> hazard, before all other logic. Negated mentions ("no cardboard used") and
   ``exceptions`` ("steel fabric") do not count; a negated mention makes an otherwise safe record uncertain;
1. exact vocabulary match on the cleaned observed condition (``"  Covered "`` -> covered);
2. whole-string phrase ("synonym") match (``"no obstruction"`` -> clear);
3. phrase scan of the observed condition, or of the note when the condition is empty:
   longest phrase first with consumed spans; a negated SAFE cue counts as the hazard condition
   (English negator within 3 preceding words, no punctuation between; Chinese negator just before
   the phrase); a negated HAZARD cue is dropped (it is not evidence of safety). Then:
   partial phrase -> partial; hazard + safe cues -> conflicting; hazard -> hazard; safe + doubt
   marker or stray negation -> uncertain; safe -> safe; only dropped hazard cues -> uncertain;
   nothing -> unknown;
4. optional LLM interpreter, accepted only for a *hazard* condition whose evidence quote occurs in
   the text. The LLM can never produce a safe condition (fail-safe asymmetry).

Positive confirmation (rule v1.3, SPEC §14.1/14.2): an outcome that would be Safe is kept only if BOTH the
observed condition and the note consist of explicit safe statements plus filler for the record's issue type
(``safe_filler.common`` + ``safe_filler.<issue_type>``, ``safe_filler_phrases``, punctuation), and no safe cue
is used as an instruction ("clear the corridor"). Anything else (damage, objects, numbers, unknown words, other
languages) makes the result uncertain (Verification Required); the evidence is the first non-filler span.
A note can never turn a non-Safe outcome into Safe.
"""
from __future__ import annotations

import functools
import logging
import re
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Optional, Tuple

from .checklist import Checklist

log = logging.getLogger(__name__)

UNKNOWN = "unknown"
METHOD_EXACT, METHOD_SYNONYM, METHOD_KEYWORD, METHOD_LLM, METHOD_NONE = "exact", "synonym", "keyword", "llm", "none"

#: ``llm_interpreter(issue_type, text) -> (condition, evidence_quote)`` (anything else is ignored).
LLMInterpreter = Callable[[str, str], Optional[Tuple[str, str]]]

EN_WINDOW = 3  # word tokens before a cue in which an English negator counts (§12.2)
ZH_WINDOW = 3  # characters before a Chinese phrase in which a Chinese negator may end (§12.2: 2; see README)

_CJK = re.compile(r"[㐀-鿿豈-﫿]")
_WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
_UN_PREFIX = re.compile(r"\bun[\s\-‐‑]+(?=[a-z])")
_PUNCT = set(",;:.!?()[]。，；：！？、")
EVIDENCE_MAX_CHARS = 100


@dataclass(frozen=True)
class Cue:
    """One phrase matched in the scanned text."""

    phrase: str
    condition: str  # condition after negation ("" for a dropped hazard cue)
    polarity: str  # "safe" | "hazard" after negation; "" when dropped
    start: int
    end: int
    negated: bool = False
    negator: str = ""
    dropped: bool = False  # negated hazard cue: not evidence of anything (§12.3)
    negator_start: int = -1


@dataclass(frozen=True)
class NormalizationResult:
    """Outcome of :func:`normalize_condition` (``condition`` is in the vocabulary or ``unknown``)."""

    condition: str
    method: str
    evidence: str = ""
    partial: bool = False
    conflicting: bool = False
    llm_suggestion: str = ""
    cues: Tuple[Cue, ...] = field(default=())
    partial_hits: Tuple[str, ...] = field(default=())
    scanned_text: str = ""
    source: str = ""  # "observed_condition" | "note" | ""
    llm_note: str = ""
    uncertain: bool = False
    doubt_hits: Tuple[str, ...] = field(default=())
    override: bool = False  # inadequate cover material (override_hazard_phrases)
    unconfirmed: bool = False  # positive confirmation failed (SPEC §14.1): evidence = first non-filler span


def clean_text(text: str | None) -> str:
    """NFKC, drop format characters (zero-width, soft hyphen, BOM), collapse spaces, lower-case,
    and join a split negative prefix ("un-covered" / "un covered" -> "uncovered")."""
    s = unicodedata.normalize("NFKC", text or "")
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Cf")
    s = " ".join(s.replace("’", "'").replace("‘", "'").split()).lower()
    return _UN_PREFIX.sub("un", s)


def is_cjk(text: str) -> bool:
    """True if the text contains CJK ideographs (matched as substrings, not words)."""
    return bool(_CJK.search(text))


@functools.lru_cache(maxsize=1024)
def phrase_pattern(phrase: str) -> re.Pattern:
    """Compiled matcher: substring for Chinese and '?', word-bounded (after cleaning) for English."""
    p = clean_text(phrase)
    if is_cjk(p) or not re.search(r"[a-z0-9]", p):
        return re.compile(re.escape(p))
    body = r"\s+".join(re.escape(w) for w in p.split(" "))
    return re.compile(rf"(?<![a-z0-9]){body}(?![a-z0-9])")


def _hits(text: str, phrases: Any) -> tuple[str, ...]:
    return tuple(dict.fromkeys(p for p in phrases if p and phrase_pattern(p).search(text)))


def find_partial(text: str, checklist: Checklist) -> tuple[str, ...]:
    """Partial / deficient-protection phrases found in the cleaned text."""
    return _hits(text, checklist.partial_phrases)


def find_doubts(text: str, checklist: Checklist) -> tuple[str, ...]:
    """Doubt markers (checklist ``doubt_phrases``) in the cleaned text."""
    return _hits(text, checklist.doubt_phrases)


_OVR_SEP = "[\\s\\-\u2010\u2011_]?"
_TOKEN = re.compile(r"[a-z0-9]+(?:[-/'][a-z0-9]+)*")


@functools.lru_cache(maxsize=256)
def override_pattern(phrase: str) -> re.Pattern:
    """Normalised matcher: case, spaces, hyphens and underscores inside the phrase ignored, plural s/es allowed."""
    p = clean_text(phrase)
    if is_cjk(p):
        return re.compile(re.escape(p))
    body = _OVR_SEP.join(re.escape(c) for c in p if c.isalnum())
    return re.compile(rf"(?<![a-z0-9]){body}(?:e?s)?(?![a-z0-9])")


@dataclass(frozen=True)
class OverrideHit:
    """One inadequate-cover-material mention."""

    phrase: str
    start: int
    end: int
    negated: bool
    in_scope: bool
    source: str


def _near_context(text: str, start: int, end: int, checklist: Checklist) -> bool:
    if is_cjk(text[start:end]) or is_cjk(text):
        if any(w in text for w in checklist.override_context("zh")):
            return True
    words = [m for m in _WORD.finditer(text)]
    idx = [i for i, m in enumerate(words) if m.start() < end and m.end() > start]
    for ctx in checklist.override_context("en"):
        for m in phrase_pattern(ctx).finditer(text):
            cidx = [i for i, w in enumerate(words) if w.start() < m.end() and w.end() > m.start()]
            if idx and cidx and min(abs(a - b) for a in idx for b in cidx) <= 4:
                return True
    return False


def find_override_hits(text: str, issue_type: str, checklist: Checklist, source: str, record_has_cue: bool
                       ) -> list[OverrideHit]:
    """Override mentions in a cleaned text with negation and cover-context scope (rule v1.3)."""
    if not text:
        return []
    taken = [False] * len(text)
    for exc in checklist.override_exceptions(issue_type):
        for m in phrase_pattern(exc).finditer(text):
            taken[m.start():m.end()] = [True] * (m.end() - m.start())
    neg_en = frozenset(clean_text(n) for n in checklist.negators)
    neg_zh = tuple(clean_text(n) for n in checklist.negators_zh)
    hits = []
    for phrase in sorted(checklist.override_hazard_phrases(issue_type), key=lambda p: -len(p)):
        for m in override_pattern(phrase).finditer(text):
            s, e = m.span()
            if any(taken[s:e]):
                continue
            taken[s:e] = [True] * (e - s)
            neg = _en_negator(text, s, [], neg_en)[0] or (_zh_negator(text, s, [], neg_zh)[0] if is_cjk(phrase) else "")
            scope = (not record_has_cue) or _near_context(text, s, e, checklist)
            hits.append(OverrideHit(phrase, s, e, bool(neg), scope, source))
    return hits


def find_overrides(text: str, issue_type: str, checklist: Checklist) -> tuple[str, ...]:
    """Inadequate cover materials mentioned in the cleaned text (normalised matching, no scope rules)."""
    return tuple(dict.fromkeys(p for p in checklist.override_hazard_phrases(issue_type)
                               if override_pattern(p).search(text)))


def _blank(chars: list[str], start: int, end: int) -> None:
    chars[start:end] = [" "] * (end - start)


def residue_spans(text: str, cues: list[Cue], issue_type: str, checklist: Checklist) -> list[tuple[int, int]]:
    """Positive confirmation (SPEC §14.1/14.2): spans of a cleaned text that are neither a matched safe cue
    (nor a dropped hazard cue with its negator) nor filler for the issue type (words, phrases, Chinese
    fragments, punctuation). Hazard cues, numbers, unknown words and other scripts are residue."""
    chars = list(text)
    for c in cues:
        if c.dropped or c.polarity == "safe":
            _blank(chars, c.start, c.end)
            if c.dropped and c.negator_start >= 0:
                _blank(chars, c.negator_start, c.negator_start + len(c.negator))
    for phrase in sorted(checklist.filler_phrases(issue_type), key=len, reverse=True):
        for m in phrase_pattern(phrase).finditer("".join(chars)):
            _blank(chars, *m.span())
    rest = "".join(chars)
    allowed = {clean_text(w) for w in checklist.filler_words(issue_type, "en")}
    bad = [m.span() for m in _TOKEN.finditer(rest) if m.group() not in allowed]
    for m in _TOKEN.finditer(rest):
        _blank(chars, *m.span())
    rest = "".join(chars)
    for frag in sorted((clean_text(z) for z in checklist.filler_words(issue_type, "zh")), key=len, reverse=True):
        for m in re.finditer(re.escape(frag), rest):
            _blank(chars, *m.span())
        rest = "".join(chars)
    punct = set(checklist.filler_punctuation) | {" "}
    bad += [(i, i + 1) for i, ch in enumerate(rest) if ch not in punct and not ch.isspace()]
    return sorted(bad)


def unconfirmed_words(text: str, cues: list[Cue], checklist: Checklist, issue_type: str = "floor_opening"
                      ) -> tuple[str, ...]:
    """Residue tokens / characters of :func:`residue_spans` (de-duplicated, in text order)."""
    return tuple(dict.fromkeys(text[s:e] for s, e in residue_spans(text, cues, issue_type, checklist)))


_CLAUSE_END = re.compile(r"[,;.!?，；。！？]")


def first_span(text: str, spans: list[tuple[int, int]], limit: int = 60) -> str:
    """The first non-filler span: from the first residue to the last residue of the same clause."""
    if not spans:
        return ""
    start = spans[0][0]
    stop = _CLAUSE_END.search(text, spans[0][1])
    bound = stop.start() if stop else len(text)
    end = max(e for s, e in spans if s < bound)
    return excerpt(text[start:end], limit)


def instruction_hits(text: str, cues: list[Cue], checklist: Checklist) -> tuple[str, ...]:
    """Safe cues used as an instruction (SPEC §14.2): 'clear the corridor', 'clear it now', 'clear corridor'."""
    form = checklist.instruction_form()
    verbs = {clean_text(v) for v in form["verbs"]}
    objects = {clean_text(o) for o in form["objects"]}
    adverbs = {clean_text(a) for a in form["adverbs"]}
    found = []
    for c in cues:
        if c.polarity != "safe" or c.negated or text[c.start:c.end] not in verbs:
            continue
        nxt = re.match(r"\s+([a-z0-9]+(?:[-/'][a-z0-9]+)*)", text[c.end:])
        if not nxt:
            continue
        word = nxt.group(1)
        at_start = not text[:c.start].strip()
        if word in objects or (at_start and word not in adverbs):
            stop = _CLAUSE_END.search(text, c.end)
            found.append(excerpt(text[c.start:stop.start() if stop else len(text)], 40))
    return tuple(found)


def _is_negator(token: str, negators: frozenset[str]) -> bool:
    return token in negators or ("n't" in negators and token.endswith("n't"))


def _inside(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(s <= pos < e for s, e in spans)


def _en_negator(text: str, start: int, spans: list[tuple[int, int]], negators: frozenset[str]
                ) -> tuple[str, int]:
    """(negator, position) among the EN_WINDOW words before ``start`` with no punctuation in between."""
    before = list(_WORD.finditer(text, 0, start))[-EN_WINDOW:]
    for m in reversed(before):
        if _PUNCT & set(text[m.end():start]):
            break
        if not _inside(m.start(), spans) and _is_negator(m.group(), negators):
            return m.group(), m.start()
    return "", -1


def _zh_negator(text: str, start: int, spans: list[tuple[int, int]], negators: tuple[str, ...]) -> tuple[str, int]:
    """(negator, position) of a Chinese negator ending within ZH_WINDOW chars before ``start``."""
    lo = max(0, start - ZH_WINDOW)
    for neg in sorted(negators, key=len, reverse=True):
        for m in re.finditer(re.escape(neg), text[: start]):
            if m.end() > lo and not _inside(m.start(), spans) and not (_PUNCT & set(text[m.end():start])):
                return neg, m.start()
    return "", -1


def find_cues(text: str, issue_type: str, checklist: Checklist) -> list[Cue]:
    """Longest-first phrase matching with consumed spans and v1.1 negation handling."""
    entries = sorted({(clean_text(p), c) for c, ps in checklist.phrases(issue_type).items() for p in ps},
                     key=lambda e: (-len(e[0]), e[0], e[1]))
    taken = [False] * len(text)
    matched: list[tuple[int, int, str, str]] = []
    for phrase, cond in entries:
        for m in phrase_pattern(phrase).finditer(text):
            s, e = m.span()
            if any(taken[s:e]):
                continue
            taken[s:e] = [True] * (e - s)
            matched.append((s, e, phrase, cond))
    matched.sort()
    spans = [(s, e) for s, e, _, _ in matched]
    neg_en = frozenset(clean_text(n) for n in checklist.negators)
    neg_zh = tuple(clean_text(n) for n in checklist.negators_zh)
    hazard = checklist.hazard_conditions(issue_type)
    cues: list[Cue] = []
    for s, e, phrase, cond in matched:
        pol = checklist.polarity(issue_type, cond)
        neg, pos = _en_negator(text, s, spans, neg_en)
        if not neg and is_cjk(phrase):
            neg, pos = _zh_negator(text, s, spans, neg_zh)
        if neg and pol == "safe" and hazard:
            cues.append(Cue(phrase, hazard[0], "hazard", s, e, negated=True, negator=neg, negator_start=pos))
        elif neg and pol == "hazard":
            cues.append(Cue(phrase, "", "", s, e, negated=True, negator=neg, dropped=True, negator_start=pos))
        else:
            cues.append(Cue(phrase, cond, pol, s, e))
    return cues


def stray_negators(text: str, cues: list[Cue], checklist: Checklist) -> tuple[str, ...]:
    """Negators outside every matched phrase and not used to negate a cue ("covered: no", "clear = false")."""
    spans = [(c.start, c.end) for c in cues]
    used_en = {c.negator for c in cues if c.negated}
    neg_en = frozenset(clean_text(n) for n in checklist.negators)
    found = [m.group() for m in _WORD.finditer(text) if not _inside(m.start(), spans)
             and _is_negator(m.group(), neg_en) and m.group() not in used_en]
    for neg in tuple(clean_text(n) for n in checklist.negators_zh):
        for m in re.finditer(re.escape(neg), text):
            if not _inside(m.start(), spans) and neg not in used_en:
                found.append(neg)
    return tuple(dict.fromkeys(found))


def _pick(conditions: list[str], preferred_order: list[str]) -> str:
    for c in preferred_order:
        if c in conditions:
            return c
    return conditions[0]


def excerpt(text: str, limit: int = EVIDENCE_MAX_CHARS) -> str:
    """Whitespace-collapsed text shortened to ``limit`` characters."""
    s = " ".join((text or "").split())
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def _classify(text: str, issue_type: str, checklist: Checklist, source: str) -> NormalizationResult:
    """Step 3: phrase scan of one cleaned text."""
    cues = tuple(find_cues(text, issue_type, checklist))
    common = dict(cues=cues, scanned_text=text, source=source, partial_hits=find_partial(text, checklist))
    active = [c for c in cues if not c.dropped]
    hazard = [c for c in active if c.polarity == "hazard"]
    safe = [c for c in active if c.polarity == "safe"]
    quote = "; ".join(text[c.start:c.end] for c in cues)
    if common["partial_hits"]:
        return NormalizationResult(UNKNOWN, METHOD_KEYWORD, "; ".join(common["partial_hits"]), partial=True, **common)
    if hazard and safe:
        return NormalizationResult(UNKNOWN, METHOD_KEYWORD, quote, conflicting=True, **common)
    if hazard:
        cond = _pick([c.condition for c in hazard], checklist.hazard_conditions(issue_type))
        return NormalizationResult(cond, METHOD_KEYWORD, quote, **common)
    if safe:
        doubts = find_doubts(text, checklist) + stray_negators(text, list(cues), checklist)
        if doubts:
            return NormalizationResult(UNKNOWN, METHOD_KEYWORD, "; ".join(doubts), uncertain=True,
                                       doubt_hits=doubts, **common)
        cond = _pick([c.condition for c in safe], checklist.safe_conditions(issue_type))
        return NormalizationResult(cond, METHOD_KEYWORD, quote, **common)
    if cues:  # only negated hazard cues: the record says something, but not a safe statement
        return NormalizationResult(UNKNOWN, METHOD_KEYWORD, quote, uncertain=True, **common)
    return NormalizationResult(UNKNOWN, METHOD_NONE, **common)


def normalize_condition(issue_type: str, observed_condition: str, note: str, checklist: Checklist,
                        llm_interpreter: LLMInterpreter | None = None) -> NormalizationResult:
    """Map an observed condition (or the note, if the condition is empty) to the vocabulary.

    Never returns a safe condition from the LLM, from a negated phrase, from a qualified statement, from
    a statement with unconfirmed extra words, or when the note contradicts it; see the module docstring.
    """
    if issue_type not in checklist.issue_types():
        return NormalizationResult(condition=UNKNOWN, method=METHOD_NONE)
    obs, note_text = clean_text(observed_condition), clean_text(note)
    record_has_cue = bool(find_cues(obs, issue_type, checklist) or find_cues(note_text, issue_type, checklist))
    hits = [h for src, t in (("observed_condition", obs), ("note", note_text))
            for h in find_override_hits(t, issue_type, checklist, src, record_has_cue)]
    active = [h for h in hits if h.in_scope and not h.negated]
    hazard = checklist.hazard_conditions(issue_type)
    if active and hazard:
        first = active[0]
        return NormalizationResult(condition=hazard[0], method=METHOD_KEYWORD,
                                   evidence="; ".join(dict.fromkeys(h.phrase for h in active)),
                                   scanned_text=obs if first.source == "observed_condition" else note_text,
                                   source=first.source, override=True)
    negated_override = tuple(dict.fromkeys(f"not {h.phrase}" for h in hits if h.negated))
    if not obs and (observed_condition or "").strip():
        # only invisible format characters: suspicious data, do not fall back to the note
        return NormalizationResult(condition=UNKNOWN, method=METHOD_NONE, source="observed_condition")
    result = _match(issue_type, obs, note_text, checklist)
    if checklist.polarity(issue_type, result.condition) == "safe":
        result = _confirm_safe(result, issue_type, obs, note_text, checklist, negated_override)
    elif negated_override and result.condition == UNKNOWN and not (result.partial or result.conflicting):
        result = replace(result, uncertain=True, method=METHOD_KEYWORD, evidence="; ".join(negated_override),
                         doubt_hits=result.doubt_hits + negated_override)
    if llm_interpreter is None or result.condition != UNKNOWN or result.partial or not result.scanned_text:
        return result
    original = observed_condition if result.source == "observed_condition" else note
    if " | note: " in result.scanned_text:
        original = f"{(observed_condition or '').strip()} | note: {(note or '').strip()}"
    return _apply_llm(result, issue_type, (original or "").strip(), checklist, llm_interpreter)


def _match(issue_type: str, obs: str, note_text: str, checklist: Checklist) -> NormalizationResult:
    """Steps 1–3: exact vocabulary, whole-string synonym, phrase scan (observed condition, else note)."""
    if obs and obs in [clean_text(v) for v in checklist.vocabulary(issue_type)]:
        return NormalizationResult(condition=obs, method=METHOD_EXACT, evidence=obs, scanned_text=obs,
                                   source="observed_condition")
    synonyms = {clean_text(p): c for c, ps in checklist.phrases(issue_type).items() for p in ps}
    if obs and obs in synonyms:
        return NormalizationResult(condition=synonyms[obs], method=METHOD_SYNONYM, evidence=obs, scanned_text=obs,
                                   source="observed_condition")
    source, text = ("observed_condition", obs) if obs else ("note", note_text)
    if not text:
        return NormalizationResult(condition=UNKNOWN, method=METHOD_NONE)
    return _classify(text, issue_type, checklist, source)


def _confirm_safe(result: NormalizationResult, issue_type: str, obs: str, note_text: str, checklist: Checklist,
                  negated_override: tuple[str, ...]) -> NormalizationResult:
    """Positive confirmation of a would-be Safe result over the whole record (SPEC §14.1): the observed
    condition AND the note may contain only explicit safe statements and filler for the issue type, and no
    safe cue may be used as an instruction. Otherwise uncertain, evidence = the first non-filler span."""
    reasons: list[str] = []
    evidence = ""
    for label, text in (("", obs), ("note: ", note_text)):
        if not text:
            continue
        cues = find_cues(text, issue_type, checklist)
        spans = residue_spans(text, cues, issue_type, checklist)
        instr = instruction_hits(text, cues, checklist)
        reasons += [f"{label}{text[s:e]}" for s, e in spans] + [f"{label}instruction: {i}" for i in instr]
        if not evidence and instr:
            evidence = f"{label}instruction: {instr[0]}"
        elif not evidence and spans:
            evidence = label + first_span(text, spans)
    reasons += list(negated_override)
    if not reasons:
        return result
    reasons = list(dict.fromkeys(reasons))
    scanned = f"{obs} | note: {note_text}" if obs and note_text else (obs or note_text)
    return replace(result, condition=UNKNOWN, uncertain=True, evidence=evidence or "; ".join(negated_override),
                   doubt_hits=result.doubt_hits + tuple(reasons), scanned_text=scanned, unconfirmed=True)


def _valid_proposal(proposal: Any) -> tuple[str, str] | None:
    if isinstance(proposal, (tuple, list)) and len(proposal) == 2 and all(isinstance(p, str) for p in proposal):
        return proposal[0], proposal[1]
    return None


def _apply_llm(result: NormalizationResult, issue_type: str, original: str, checklist: Checklist,
               interpreter: LLMInterpreter) -> NormalizationResult:
    """Ask the interpreter; accept only an evidenced hazard condition (fail-safe asymmetry)."""
    try:
        proposal = interpreter(issue_type, original)
    except Exception as exc:  # network, parsing … never break the deterministic pipeline
        log.warning("LLM interpreter failed (%s); condition stays unknown", type(exc).__name__)
        return replace(result, llm_note=f"interpreter error: {type(exc).__name__}")
    valid = _valid_proposal(proposal)
    if valid is None:
        return replace(result, llm_note="ignored: malformed interpreter reply")
    cond, quote = clean_text(valid[0]), clean_text(valid[1])
    polarity = checklist.polarity(issue_type, cond)
    if not quote or quote not in result.scanned_text:
        return replace(result, llm_suggestion=cond, llm_note="rejected: evidence quote not found in the record text")
    if polarity == "hazard":
        return replace(result, condition=cond, method=METHOD_LLM, evidence=quote,
                       llm_suggestion=cond, llm_note="accepted: evidenced hazard condition")
    if polarity == "safe":
        return replace(result, llm_suggestion=cond, llm_note="not applied: an LLM may not set a safe condition; "
                                                             "verify on site")
    return replace(result, llm_suggestion=cond, llm_note="not applied: no hazard condition proposed")
