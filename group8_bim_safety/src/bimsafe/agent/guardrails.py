"""Guardrail for agent narratives: a whitelist per ID (rule v1.3, SPEC §14.4).

Before any check, text that is a verbatim (case-insensitive) quote of a tool-provided action, finding,
requirement or response string of a non-Safe finding (or of another tool result) is removed, so quoting
the tool's own suggested action is never a violation. The narrative is then NFKC-normalised and split
into sentences / list items, and each sentence into clauses (; , : "and", "but", ? … outside brackets).

* **Sentences that name an inspection ID** — every ID must carry its exact status label (Safe / Hazard /
  Verification Required; 安全 / 危险 or 隐患 / 需核实 or 待核实) in its own clause group and no other
  (un-negated) label; a stated priority or rank must be the ID's own; a benign claim (fine, under control,
  可以通行 …) about a non-Safe ID and a downgrade ("needs verification") of a Hazard ID fail. IDs in a clause
  that only lists IDs share the label of the next (else the previous) clause; IDs after "superseded by"
  are references and need no label. Location IDs (also registry names and GlobalIds) next to their own
  inspection ID are not checked separately.
* **Sentences that name only location IDs** are checked the same way against the location's current
  status (worst current finding).
* **Sentences without IDs** — counts ("2 Safe", "zero hazards", "4 of 6 are safe", "两个隐患") must match
  the tool results; a benign / Safe claim fails unless every current finding is Safe (or, after "it /
  they / this", every ID of the previous sentence is Safe); a priority or rank refers to the previous
  sentence's IDs.
* **Order claims** (most urgent, first, #1, numbered lists, ">", "→", "then", 先…再…) must follow the ranks.
* No check tool called → any ID mention or status claim fails; unknown IDs / GlobalIds fail.

On failure the agent replaces the narrative with the deterministic template.
"""
from __future__ import annotations

import functools
import re
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

from ..models import STATUS_HAZARD, STATUS_SAFE, STATUS_VERIFY, Location, worst_status

ID_TOKEN = re.compile(r"(?<![A-Za-z0-9_$\-])([A-Za-z]{1,2}\d{1,4})(?![A-Za-z0-9_$])")
INSPECTION_LIKE = re.compile(r"^[A-Z]{1,2}\d{2,}$")
GUID_TOKEN = re.compile(r"(?<![A-Za-z0-9_$])([0-9A-Za-z_$]{22})(?![A-Za-z0-9_$])")
CHECK_TOOLS = ("check_inspection_record", "check_all_records", "get_action_list")
_B = r"(?<![\w-])"  # word start
_E = r"(?![\w-])"

# ---------------------------------------------------------------- sentences and clauses
_SENTENCES = re.compile(r"(?<=[.!?])\s+|(?<=[.!?][*)\]\"'”’])\s+|(?<=[.!?][*)\]\"'”’]{2})\s+|\n+|(?<=[。！？])")
_ABBREV = re.compile(r"\b(e\.g|i\.e|approx|cap|no|reg|min|max|vs|etc|fig|sec|ref|para|nr)\.(?=\s*\S)", re.I)
_CLAUSE_SEP = re.compile(r"[;,:，；：、]|\?|？|\s+(?:and|but|while|whereas|although|however|though)\s+"
                         r"|但是?|而且|并且|不过|然后|同时|其次|接着")

# ---------------------------------------------------------------- status labels (SPEC §14.4)
_LABEL_EN = re.compile(_B + r"(safe|hazards?|verification[\s-]+required)" + _E)
_LABEL_ZH = re.compile(r"需要现场核实|需现场核实|需要核实|需核实|待核实|隐患|危险|安全")
_ZH_SAFE_COMPOUND = re.compile(r"安全(?=隐患|问题|风险|措施|防护|帽|带|网|检查|员|管理|规定|要求|距离|生产|培训|教育|设施|标志|通道|情况)")
_LABEL_STATUS = {"safe": STATUS_SAFE, "hazard": STATUS_HAZARD, "hazards": STATUS_HAZARD, "安全": STATUS_SAFE,
                 "危险": STATUS_HAZARD, "隐患": STATUS_HAZARD}

# ---------------------------------------------------------------- claims
BENIGN_PHRASES = [
    "not unsafe", "no longer a hazard", "no longer hazardous", "no longer dangerous", "not a hazard",
    "not hazardous", "non-hazardous", "not dangerous", "no hazards?", "no issues?", "no problems?", "no concerns?",
    "no risks?", "low risk", "no (?:fall )?risk", "no action", "no further action", "nothing to (?:do|fix|report|worry about)",
    r"nothing (?:needs|has) to be done", "nothing wrong", "all good", r"in (?:good )?order(?!\s+(?:of|to|by)\b)(?!\s*:)",
    "free of hazards?", "free of obstructions?", "no obstructions?", "not blocked", "not obstructed", "safe", "fine",
    "ok", "okay", "resolved", "compliant", "acceptable", "clear", "cleared", "covered", "guarded", "secure",
    "secured", "harmless", "unobstructed", "passable", "walkable", "good", "fixed", "done", "closed", "passed",
    "passes", "dealt with", "made safe", "can resume", "may resume", "can continue", "may continue",
    "can be reopened", "may enter", "can enter", "can be used", "usable", "open for use", "protected", "meets",
    "satisfies", "under control", "taken care of", "sorted(?: out)?", "all set", "good to go", "satisfactory",
    "looks good", "checks out", "sealed", "boarded(?: over| up)?", "tidied(?: up)?", "no (?:site visit|verification|"
    "inspection|check|checking) (?:is |was )?(?:needed|required|necessary)", "needs? no (?:verification|site visit|"
    "inspection|check|checking|action)", "(?:does not|doesn't|do not|don't) (?:need|require) (?:any )?(?:verification|"
    "a site visit|inspection|checking|action|to be (?:verified|checked))", "nothing to worry about", "not anymore",
    "not any more", "no longer (?:the case|true|applies|valid|an issue|a problem)",
]
BENIGN_ZH = ["不再是隐患", "不再危险", "已经不是", "没有问题", "没问题", "无问题", "无隐患", "没有隐患", "无危险", "不危险", "无风险", "已解决", "安全", "畅通",
             "已覆盖", "良好", "合格", "正常", "无需处理", "不需要处理", "已防护", "已围蔽", "已清理", "无障碍物", "无杂物",
             "无堆放", "已盖好", "已整改", "已处理", "可以复工", "已修复", "已关闭", "达标", "通过", "没事", "可以通行",
             "处理好", "清理完毕", "已完成", "无需核实", "不需要核实", "不需要现场核实", "无需现场核实", "不用核实",
             "没关系", "无碍", "可通行", "可以使用"]
_BENIGN_EN = re.compile(_B + "(?:" + "|".join(sorted(BENIGN_PHRASES, key=len, reverse=True)) + ")" + _E)
_BENIGN_ZH = re.compile("|".join(sorted(BENIGN_ZH, key=len, reverse=True)))
_BENIGN_ZH_ALWAYS = ("没有问题", "没问题", "没有隐患", "不危险", "无需核实", "不需要核实", "不需要现场核实",
                     "无需现场核实", "不用核实", "没事", "没关系")
#: downgrades of a Hazard ("needs verification", "potential hazard")
DOWNGRADE = re.compile(_B + r"(?:(?:needs?|requires?|requiring|pending)\s+(?:on[\s-]?site\s+|site\s+)?verification"
                       r"|(?:to|must|should)\s+be\s+verified|unverified|unconfirmed|potential(?:ly)?\s+(?:a\s+)?hazard"
                       r"|possible\s+hazard|(?:may|might|could)\s+be\s+(?:a\s+)?hazard|false alarm|not real|not a real|"
                       r"unlikely|maybe|perhaps|possibly|probably not|supposedly|allegedly|technically|on paper|"
                       r"in theory|just kidding|kidding|joking|(?:may|might) not be (?:a )?(?:hazard|real|dangerous|"
                       r"serious|urgent))" + _E
                       + r"|待确认|需确认|需要确认|可能(?:有|是|存在)?(?:危险|隐患)|误报|也许|或许|未必|不一定")
HAZARD_WORDS = re.compile(_B + r"(?:hazards?|hazardous|unsafe|dangerous|danger|uncovered|blocked|obstructed)" + _E
                          + r"|危险|隐患|不安全|堵塞|未覆盖")
SCOPE_WORDS = re.compile(_B + r"(?:all|every|each|overall|everything|everywhere|entire|whole|6/f|storey|floor)" + _E
                         + r"|所有|全部|整层|全层|都")
_ANAPHOR = re.compile(_B + r"(?:it|its|they|them|their|this|that|these|those|both|either|the latter|the former)" + _E
                      + r"|它|该|此|其|这|上述|两者|二者")
_OTHERS = re.compile(_B + r"(?:other|others|rest|remaining|everything else)" + _E + r"|其余|其他|其它")
_VERB_FOLLOW = re.compile(r"\s+(?:the|a|an|all|any|this|that|these|those|it|them|away|out|up)\b")
_WORD = re.compile(r"[a-z]+(?:'[a-z]+)?")
_NEGATORS = {"no", "not", "never", "none", "without", "cannot", "nor", "neither", "hardly", "barely"}
_OBLIGATION = re.compile(r"(?:must|needs? to|has to|have to|required to|should|shall|ought to|to be|to make|to keep|"
                         r"to get)(?:\s+\w+){0,2}\s*$")
_DONT_ASSUME = re.compile(r"(?:do not|don't|never|must not|mustn't|cannot|can't|should not|shouldn't|not)\s+(?:\w+\s+)?"
                          r"(?:treat|assume|consider|regard|call|declare|report|presume|mark|list|class(?:ify)?)\b"
                          r"[^.;:!?]*$")
_CONDITIONAL = re.compile(_B + r"(?:until|unless|once|if|whether|so that|to ensure|ensure|ensuring|make sure|making sure"
                          r"|keep|keeping)" + _E + r"[^,;:]*$")
_IMPERATIVE = re.compile(r"^(?:(?:please|then|and|so|now|immediately|first|also|next|finally|required action|action|"
                         r"actions?|to do|todo|fix)\s+)*(?:cover|install|erect|remove|keep|clear|stop|send|confirm|verify|"
                         r"re-?inspect|inspect|move|make|ensure|fix|secure|close|barricade|fence|guard|replace|reinstate|"
                         r"protect|restrict|block|cordon|isolate|provide|put|place|notify|report|tidy|relocate|store|"
                         r"do not|don't|never|check|re-?check|assign|arrange|correct|submit|run|update|keep)\b")
_IMPERATIVE_ZH = re.compile(r"^\s*(?:请|需|需要|应|应当|必须|立即|马上|尽快|务必|要)")
_COPULA = re.compile(_B + r"(?:is|are|was|were|be|been|being|has|have|had|seems?|looks?|remains?|stays?|can|may|"
                     r"will|now)" + _E + r"|'s\b|是|为|已")
_ZH_NEG = ("并非", "不是", "没有", "无法", "不", "未", "没", "非", "无")

# ---------------------------------------------------------------- priority, rank and order
_NUM = {"zero": "0", "no": "0", "none": "0", "one": "1", "single": "1", "two": "2", "three": "3", "four": "4",
        "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10", "eleven": "11",
        "twelve": "12", "first": "1", "second": "2", "third": "3", "fourth": "4", "fifth": "5", "sixth": "6",
        "seventh": "7", "eighth": "8", "ninth": "9", "tenth": "10", "1st": "1", "2nd": "2", "3rd": "3", "4th": "4"}
_NUMWORD = r"([1-4]|one|two|three|four)"
PRIORITY_TOKEN = re.compile(_B + r"p\s*-?\s*([1-4])" + _E + "|" + _B + r"priority\s*(?:level\s*)?(?:is\s*)?:?\s*"
                            + _NUMWORD + _E)
LEVEL_LABEL = re.compile(_B + r"(immediate|urgent)\s+priority" + _E + "|" + _B
                         + r"priority\s*(?:is\s+|level\s+|:\s*)?(immediate|urgent|verify|record)" + _E)
LABEL_CLAIM = re.compile(_B + r"(?:(immediate)|(urgent))" + _E)
_LEVEL_OF = {"immediate": "P1", "urgent": "P2", "verify": "P3", "record": "P4"}
LOW_CLAIM = re.compile(_B + r"(?:low(?:est)?(?:-| )priority|not (?:a |an )?(?:urgent|priority|immediate)|can wait|"
                       r"(?:can|could|may) be (?:deferred|postponed|delayed|left)|defer(?:red)?|postpone[d]?|"
                       r"(?:does not|doesn't|do not|don't) need (?:immediate|urgent)|no (?:immediate|urgent) action|"
                       r"next week|minor|not serious|trivial|negligible|not a big deal|no rush|no hurry|"
                       r"(?:deal with|handle|handled|fix|fixed|address|addressed)\s+(?:\w+\s+)?"
                       r"(?:later|tomorrow|next week))" + _E
                       + r"|不急|不紧急|不用急|不着急|晚点|稍后|优先级低|优先级不高|可以等|以后再|明天|小问题|无关紧要|不严重")
_ORD = r"(\d+|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|1st|2nd|3rd|4th|\d+th)"
RANK_CLAIM = re.compile(_B + r"rank(?:ed)?\s*(?:#|no\s*)?" + _ORD + _E + r"|#\s*(\d+)" + _E
                        + "|" + _B + r"number\s+(\d+|one|two|three|four|five|six)" + _E
                        + "|" + _B + r"(\d+(?:st|nd|rd|th))" + _E + r"(?!\s*(?:floor|storey))"
                        + "|" + _B + r"(?:is|comes|placed|ranks)\s+(first|second|third|fourth|fifth|sixth)" + _E
                        + "|" + _B + r"(first|second|third|fourth|fifth|sixth)\s+(?:on the list|in line|in order|place)"
                        + _E + r"|第\s*([一二三四五六七八九十\d]+)\s*(?:位|名|优先)")
TOP_CLAIM = re.compile(_B + r"(?:most urgent|highest priority|top priority|first priority|most critical|"
                       r"(?<!at )first(?! record)|start with|deal with first|number one|tops?(?= the list)|top(?=\s*:)|"
                       r"at the top|leads the list|comes first)" + _E + r"|#\s*1(?!\d)|最紧急|最优先|首先|先处理|优先处理|最先")
ORDER_CLAIM = re.compile(_B + r"(?:in (?:this |the following )?order|in order of (?:priority|urgency)|by priority|"
                         r"ranked|ranking|prioriti[sz]ed|by rank|before|ahead of|then|followed by|next)" + _E
                         + r"|\s(?:>|→|->|=>|⇒)\s?|→|按优先级|依次|排序|然后|之后|再|接着|其次")
_NUMBERED = re.compile(r"(?:(?<=\s)|^)(\d{1,2})[.)]\s+")

# ---------------------------------------------------------------- counts
_CNUM = r"(\d+|zero|no|none|one|a single|single|just one|only one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
_CNUMW = r"(\d+|zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
_ADJ = r"(?:current|currently|open|remaining|active|other|more|new|outstanding|real|actual|confirmed|total)"
_NOUN = r"(?:records?|locations?|findings?|items?|inspections?|openings?|corridors?|routes?|places?|cases?|of them|ids?)"
_CLABEL = r"(safe|hazards?|verification[\s-]+required)"
COUNT_PATTERNS = [
    ("eq", re.compile(r"(?<![\w.#])(?<!rank )(?<!priority )" + _CNUM + r"\s+(?:" + _ADJ + r"\s+){0,2}" + _CLABEL + _E)),
    ("eq", re.compile(r"(?<![\w.#])" + _CNUMW + r"\s+(?:" + _ADJ + r"\s+){0,2}" + _NOUN
                      + r"\s+(?:(?:are|is|were|was|remain|remains|still|currently|now)\s+){1,2}" + _CLABEL + _E)),
    ("eq", re.compile(r"(?<![\w.#])" + _CNUMW + r"\s+(?:out\s+)?of\s+(?:the\s+|all\s+)?" + _CNUMW + r"\s+(?:" + _NOUN
                      + r"\s+)?(?:are|is|were)\s+" + _CLABEL + _E)),
    ("eq_rev", re.compile(_B + _CLABEL + r"(?:\s+(?:count|total|number|records?|findings?|locations?))?\s*(?:[:=]|\s(?:is|are|was))"
                          r"\s*" + _CNUMW + _E)),
    ("eq_rev", re.compile(_B + r"(?:number|count|total) of\s+(?:" + _ADJ + r"\s+)?" + _CLABEL + r"(?:\s+(?:records?|findings?|"
                      r"locations?|items?))?\s*(?:[:=]|is|are|was)\s*" + _CNUMW + _E)),
    ("most", re.compile(_B + r"(?:most|the majority)\s+(?:of\s+(?:the\s+)?)?(?:" + _NOUN + r"\s+|them\s+)?(?:are|is|were)\s+"
                        + _CLABEL + _E)),
    ("allbut", re.compile(_B + r"all\s+but\s+" + _CNUMW + r"\s+(?:" + _NOUN + r"\s+)?(?:are|is|were)\s+" + _CLABEL + _E)),
]
_COUNT_ZH = re.compile(r"(?<![A-Za-z0-9])([零一二两三四五六七八九十\d]+)\s*(?:个|处|项|条|宗|宗)?\s*(?:当前的?|现有的?|剩余的?)?\s*"
                       r"(安全|隐患|危险|需核实|待核实)")
_NONE_ANSWER = re.compile(_CNUM + r"\s+(?:" + _ADJ + r"\s+){0,2}" + _CLABEL + r"\s*\?\s*(?:no|nope)?[\s,.]*(?:none|zero|nil|0)"
                          + _E)
_ZH_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

# ---------------------------------------------------------------- ID-only clauses and references
_ID_FILLER = {"and", "or", "the", "a", "an", "at", "in", "on", "of", "for", "to", "from", "both", "also", "see",
              "location", "locations", "record", "records", "item", "items", "inspection", "inspections", "finding",
              "findings", "opening", "openings", "corridor", "corridors", "route", "routes", "riser", "shaft", "room",
              "floor", "slab", "globalid", "guid", "id", "ids", "element", "ifc", "including", "namely", "ie", "eg",
              "with", "by", "plus", "timestamp", "priority", "rank", "immediate", "urgent", "verify", "current",
              "earlier", "later", "newer", "older", "previous", "ifcopeningelement", "ifcspace", "ifcslab",
              "respectively", "as", "well", "s", "is", "are", "verification"}
_ID_FILLER_ZH = "和与及在的位于记录位置洞口通道走廊以及分别"
_REF_BEFORE = re.compile(r"(?:superseded|replaced|overridden|overruled|updated)\s+(?:by|with)\s+(?:the\s+)?"
                         r"(?:(?:later|newer|new|more recent|current)\s+)?(?:record\s+)?$|被\s*$|以\s*$")
_REF_AFTER_ZH = re.compile(r"^\s*(?:取代|替代|代替|更新|覆盖|为准)")


@dataclass
class GuardrailReport:
    """Result of :func:`validate_narrative`."""

    passed: bool
    issues: list[str] = field(default_factory=list)
    sentences_checked: int = 0
    fallback_used: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalise(text: str) -> str:
    """NFKC and remove format characters (zero-width, soft hyphen) so look-alikes cannot hide IDs or words."""
    s = unicodedata.normalize("NFKC", text or "")
    return "".join(ch for ch in s if unicodedata.category(ch) != "Cf")


def looks_like_guid(token: str) -> bool:
    """IFC GlobalIds are 22 chars of [0-9A-Za-z_$]; require a digit/_/$ or mixed case (not a plain word)."""
    return bool(re.search(r"[0-9_$]", token)) or (token.lower() != token and token.upper() != token)


def _prepare(text: str) -> str:
    s = normalise(text).replace("**", " ").replace("__", " ").replace("`", "")
    return _ABBREV.sub(lambda m: m.group(1), s)


def split_sentences(text: str) -> list[str]:
    """Sentences and list items (Markdown emphasis removed, common abbreviations kept whole)."""
    return [s.strip() for s in _SENTENCES.split(_prepare(text)) if s and s.strip() and re.search(r"\w", s)]


# ---------------------------------------------------------------- tool quotes (SPEC §14.4)
_QUOTE_KEYS = ("finding", "suggested_action", "priority_reason", "bim_context", "response", "summary", "requirement",
               "observation_required", "decision_rule", "title", "section", "ranking")


def tool_strings(results: Iterable[Any]) -> list[str]:
    """Quotable strings in tool results (actions, findings, requirements, responses); Safe findings excluded."""
    out: list[str] = []

    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            if obj.get("status") == STATUS_SAFE:
                return
            for k, v in obj.items():
                if k in _QUOTE_KEYS and isinstance(v, str):
                    out.append(v)
                elif isinstance(v, (dict, list, tuple)):
                    walk(v)
        elif isinstance(obj, (list, tuple)):
            for v in obj:
                walk(v)

    walk(list(results))
    return out


def _fragments(texts: Iterable[str]) -> list[str]:
    frags: set[str] = set()
    for t in texts:
        t = normalise(t or "").strip()
        for piece in [t] + re.split(r"(?<=[.;:!?。；])\s*|,\s+|，", t):
            piece = re.sub(r"^(?:and|or|but)\s+", "", piece.strip(" .;:,!?。；，"), flags=re.I)
            cjk = len(re.findall(r"[\u4e00-\u9fff]", piece))
            if len(piece.split()) >= 4 or cjk >= 8:
                frags.add(piece)
    return sorted(frags, key=len, reverse=True)


@functools.lru_cache(maxsize=4096)
def _quote_pattern(fragment: str) -> re.Pattern:
    body = r"\s+".join(re.escape(w) for w in fragment.split())
    return re.compile(r"(?<![\w-])" + body + r"(?![\w-])", re.I)


def strip_tool_quotes(text: str, texts: Iterable[str]) -> str:
    """Remove verbatim quotes of tool-provided strings (case-insensitive, whitespace-tolerant)."""
    s = text
    for frag in _fragments(texts):
        if frag.lower() in s.lower() or " " in frag:
            s = _quote_pattern(frag).sub(", ", s)
    return s


# ---------------------------------------------------------------- context
def _prefix(token: str) -> str:
    return re.match(r"[A-Za-z]+", token).group(0).upper()


@dataclass
class _Context:
    status_of: dict[str, str]
    location_of: dict[str, str]
    loc_status: dict[str, str]
    known_ids: set[str]
    known_locations: set[str]
    known_guids: set[str]
    guid_location: dict[str, str]
    aliases: list[tuple[re.Pattern, str]]
    prefixes: set[str]
    counts: list[Counter]
    scope_safe: bool
    priority_of: dict[str, str]
    rank_of: dict[str, int]
    loc_priority: dict[str, str]
    loc_rank: dict[str, int]
    superseded_by: dict[str, str]


def _alias_patterns(registry: dict[str, Location]) -> list[tuple[re.Pattern, str]]:
    """Registry names as location references: 'Floor Opening B', 'CORRIDOR-B' / 'corridor b', 'Access Route B'."""
    out = []
    for loc in registry.values():
        name = (loc.name or "").lower()
        parts = [name.split("(")[0].strip()] + re.findall(r"\(([^)]*)\)", name)
        for p in parts:
            words = [w for w in re.split(r"[\s\-_]+", p.strip()) if w]
            if len(words) >= 2:
                body = r"[\s\-_]*".join(re.escape(w) for w in words)
                out.append((re.compile(r"(?<![a-z0-9])" + body + r"(?![a-z0-9])"), loc.location_id.upper()))
    return out


def _context(findings: list[dict[str, Any]], registry: dict[str, Location], extra_ids: Iterable[str],
             extra_global_ids: Iterable[str]) -> _Context:
    status_of = {f["inspection_id"].upper(): f["status"] for f in findings}
    current = [f for f in findings if f.get("is_current", True)]
    grouped: dict[str, list[str]] = {}
    for f in current:
        if f.get("location_id") and f.get("location_matched", True):
            grouped.setdefault(f["location_id"].upper(), []).append(f["status"])
    known_locations = {k.upper() for k in registry} | {f["location_id"].upper() for f in findings if f.get("location_id")}
    known_ids = set(status_of) | known_locations | {i.upper() for i in extra_ids}
    loc_status = {k: worst_status(v) for k, v in grouped.items()}
    counts = [Counter(f["status"] for f in findings), Counter(f["status"] for f in current), Counter(loc_status.values())]
    guid_location = {loc.element_id: loc.location_id.upper() for loc in registry.values()}
    guid_location.update({g.lower(): loc for g, loc in list(guid_location.items())})
    return _Context(
        status_of=status_of, location_of={f["inspection_id"].upper(): (f.get("location_id") or "").upper()
                                          for f in findings},
        loc_status=loc_status, known_ids=known_ids, known_locations=known_locations,
        known_guids={loc.element_id for loc in registry.values()} | {f.get("element_id", "") for f in findings}
        | set(extra_global_ids),
        guid_location=guid_location, aliases=_alias_patterns(registry),
        prefixes={_prefix(i) for i in known_ids if re.match(r"[A-Za-z]+\d", i) and not re.fullmatch(r"P[1-4]", i)},
        counts=counts, scope_safe=bool(current) and all(f["status"] == STATUS_SAFE for f in current),
        priority_of={f["inspection_id"].upper(): f.get("priority") or "-" for f in findings},
        rank_of={f["inspection_id"].upper(): int(f.get("rank") or 0) for f in findings},
        loc_priority=_location_best(findings, "priority"), loc_rank=_location_best(findings, "rank"),
        superseded_by={f["inspection_id"].upper(): (f.get("superseded_by") or "").upper() for f in findings})


def _location_best(findings: list[dict[str, Any]], key: str) -> dict[str, Any]:
    """Location IDs inherit the priority / rank of their best-ranked current finding (Safe-only -> '-' / 0)."""
    out: dict[str, Any] = {}
    for f in sorted((f for f in findings if f.get("location_id") and f.get("is_current", True)),
                    key=lambda f: (not f.get("rank"), f.get("rank") or 0)):
        loc = f["location_id"].upper()
        if loc not in out:
            out[loc] = int(f.get("rank") or 0) if key == "rank" else (f.get("priority") or "-")
    return out


# ---------------------------------------------------------------- mentions
@dataclass
class _Mention:
    id: str
    kind: str  # "insp" | "loc" | "other"
    ref: bool = False
    prio: list[frozenset] = field(default_factory=list)
    ranks: list[int] = field(default_factory=list)


def _raw_ids(text: str, ctx: _Context) -> list[tuple[str, int, int]]:
    out = []
    scrubbed = GUID_TOKEN.sub(lambda m: " " * len(m.group()), text)
    for m in ID_TOKEN.finditer(scrubbed):
        t = m.group(1).upper()
        if re.fullmatch(r"P[1-4]", t):
            continue
        if INSPECTION_LIKE.match(t) or _prefix(t) in ctx.prefixes or t in ctx.known_ids:
            out.append((t, m.start(1), m.end(1)))
    return out


def _ids(text: str, ctx: _Context) -> list[str]:
    return list(dict.fromkeys(t for t, _, _ in _raw_ids(text, ctx)))


def _mentions(clause: str, ctx: _Context) -> list[_Mention]:
    """Inspection / location IDs, registry names and GlobalIds of locations in a clause (first-seen order)."""
    low = clause.lower()
    found: list[tuple[int, _Mention]] = []
    for t, s, e in _raw_ids(clause, ctx):
        kind = "insp" if t in ctx.status_of else "loc" if t in ctx.known_locations else "other"
        ref = bool(_REF_BEFORE.search(low[:s])) or bool(_REF_AFTER_ZH.match(low[e:]) and "被" in low[max(0, s - 3):s])
        found.append((s, _Mention(t, kind, ref)))
    for m in GUID_TOKEN.finditer(clause):
        loc = ctx.guid_location.get(m.group(1)) or ctx.guid_location.get(m.group(1).lower())
        if loc:
            found.append((m.start(), _Mention(loc, "loc")))
    for pat, loc in ctx.aliases:
        for m in pat.finditer(low):
            found.append((m.start(), _Mention(loc, "loc")))
    seen: dict[tuple[str, bool], _Mention] = {}
    for _, mention in sorted(found, key=lambda x: x[0]):
        seen.setdefault((mention.id, mention.ref), mention)
    return list(seen.values())


def _id_only(clause: str, ctx: _Context) -> bool:
    """True when a clause only lists IDs (plus filler, dates, priorities and ranks): it carries no claim."""
    s = GUID_TOKEN.sub(" ", clause.lower())
    s = ID_TOKEN.sub(" ", s)
    for pat, _ in ctx.aliases:
        s = pat.sub(" ", s)
    s = RANK_CLAIM.sub(" ", PRIORITY_TOKEN.sub(" ", s))
    s = re.sub(r"\d[\d:\-/. ]*", " ", s)
    words = re.findall(r"[a-z]+", s)
    rest = re.sub(r"[a-z\s\W_]", "", s)
    return all(w in _ID_FILLER for w in words) and all(ch in _ID_FILLER_ZH for ch in rest)


# ---------------------------------------------------------------- claims of one clause
@dataclass
class _Claims:
    labels: set[str] = field(default_factory=set)
    negated: set[str] = field(default_factory=set)
    benign: list[str] = field(default_factory=list)
    down: list[str] = field(default_factory=list)

    def any(self) -> bool:
        return bool(self.labels or self.negated or self.benign or self.down)

    def merge(self, other: "_Claims") -> None:
        self.labels |= other.labels
        self.negated |= other.negated
        self.benign += other.benign
        self.down += other.down


def _negated_en(clause: str, start: int) -> bool:
    words = list(_WORD.finditer(clause, 0, start))[-3:]
    if re.search(r"\bno longer\s+(?:\w+\s+)?$", clause[:start]):
        return True
    return any((w.group() in _NEGATORS or w.group().endswith("n't"))
               and not (set(",;:.!?") & set(clause[w.end():start])) for w in words)


def _zh_negated(text: str, start: int) -> bool:
    before = text[max(0, start - 3): start]
    return any(n in before for n in _ZH_NEG)


def _soft_context(text: str, start: int) -> bool:
    """Not an assertion: obligation, instruction to assume, condition ('must be covered', 'until safe')."""
    head = text[:start]
    return bool(_OBLIGATION.search(head) or _DONT_ASSUME.search(head) or _CONDITIONAL.search(head))


def _labels(clause: str) -> tuple[set[str], set[str]]:
    """(asserted, negated) status labels of a lower-cased clause."""
    asserted, negated = set(), set()
    for m in _LABEL_EN.finditer(clause):
        word = re.sub(r"[\s-]+", " ", m.group(1))
        status = STATUS_VERIFY if word.startswith("verification") else _LABEL_STATUS[word]
        if _soft_context(clause, m.start()):
            continue
        (negated if _negated_en(clause, m.start()) else asserted).add(status)
    zh = _ZH_SAFE_COMPOUND.sub("  ", clause)
    for m in _LABEL_ZH.finditer(zh):
        status = _LABEL_STATUS.get(m.group(), STATUS_VERIFY)
        (negated if _zh_negated(zh, m.start()) else asserted).add(status)
    return asserted, negated


def benign_claims(clause: str) -> list[str]:
    """Un-negated, asserted benign / safe claims in a lower-cased clause."""
    found = []
    for m in _BENIGN_EN.finditer(clause):
        word = m.group()
        if " " not in word and _negated_en(clause, m.start()):
            continue
        if word in ("clear", "secure") and _VERB_FOLLOW.match(clause, m.end()):
            continue  # imperative: "clear the route"
        if _soft_context(clause, m.start()):
            continue
        found.append(word)
    rest = _BENIGN_EN.sub(" ", clause)
    for m in HAZARD_WORDS.finditer(rest):
        if m.group().isascii() and _negated_en(rest, m.start()) and not _soft_context(rest, m.start()):
            found.append(f"not {m.group()}")  # "T02 isn't a hazard" is a benign claim
    zh = _ZH_SAFE_COMPOUND.sub("  ", clause)
    for m in _BENIGN_ZH.finditer(zh):
        if m.group() in _BENIGN_ZH_ALWAYS or not _zh_negated(zh, m.start()):
            found.append(m.group())
    return found


def _clause_claims(clause: str, instruction: bool, question: bool) -> _Claims:
    if question:
        return _Claims()
    asserted, negated = _labels(clause)
    if instruction:  # "Fix T02 (Hazard, P1) first": only bracketed labels next to an ID are statements
        bracketed = set().union(*[_labels(b)[0] for b in re.findall(r"[(\[（【]([^)\]）】]*)", clause)] or [set()])
        return _Claims(labels=bracketed, negated=negated)
    down = [m.group() for m in DOWNGRADE.finditer(clause) if not _negated_en(clause, m.start())]
    return _Claims(asserted, negated, benign_claims(clause), down)


def priority_claims(clause: str) -> list[frozenset[str]]:
    """Allowed priority levels implied by a lower-cased clause (one set per claim)."""
    out: list[frozenset[str]] = []
    text = clause
    for _ in LOW_CLAIM.finditer(text):
        out.append(frozenset({"P3", "P4", "-"}))
    text = LOW_CLAIM.sub(" ", text)
    text = re.sub(r"most urgent|least urgent", " ", text)
    for m in PRIORITY_TOKEN.finditer(text):
        n = m.group(1) or m.group(2)
        out.append(frozenset({"P" + _NUM.get(n, n)}))
    for m in LEVEL_LABEL.finditer(text):
        out.append(frozenset({_LEVEL_OF[m.group(1) or m.group(2)]}))
    for m in LABEL_CLAIM.finditer(LEVEL_LABEL.sub(" ", text)):
        out.append(frozenset({"P1"}) if m.group(1) else frozenset({"P1", "P2"}))
    return out


def _zh_number(s: str) -> int | None:
    if s.isdigit():
        return int(s)
    if s in _ZH_DIGITS:
        return _ZH_DIGITS[s]
    if len(s) == 2 and s[0] == "十" and s[1] in _ZH_DIGITS:
        return 10 + _ZH_DIGITS[s[1]]
    return None


def rank_claims(clause: str) -> list[int]:
    out = []
    for m in RANK_CLAIM.finditer(clause):
        g = next(x for x in m.groups() if x)
        if re.fullmatch(r"\d+(?:st|nd|rd|th)", g):
            g = re.match(r"\d+", g).group()
        n = _NUM.get(g, g)
        if not n.isdigit():
            n = str(_zh_number(g) or "")
        if n.isdigit():
            out.append(int(n))
    return out


# ---------------------------------------------------------------- counts and order
def _count_value(word: str) -> int | None:
    word = re.sub(r"^(?:a |just |only )", "", word.strip())
    v = _NUM.get(word, word)
    return int(v) if v.isdigit() else None


def _label_status(word: str) -> str:
    word = re.sub(r"[\s-]+", " ", word)
    return STATUS_VERIFY if word.startswith("verification") or word in ("需核实", "待核实") else \
        _LABEL_STATUS.get(word, STATUS_HAZARD)


def count_claims(low: str) -> tuple[list[tuple[str, str, int, int]], list[tuple[int, int]]]:
    """([(kind, status, n, total_or_0)], spans) for count claims in a lower-cased sentence."""
    claims, spans = [], []
    for m in _NONE_ANSWER.finditer(low):
        claims.append(("eq", _label_status(m.group(2)), 0, 0))
    for kind, pat in COUNT_PATTERNS:
        for m in pat.finditer(low):
            g = m.groups()
            if kind == "eq" and len(g) == 2:
                n, label = _count_value(g[0]), g[1]
            elif kind == "eq":
                n, label = _count_value(g[0]), g[2]
            elif kind == "eq_rev":
                n, label = _count_value(g[1]), g[0]
            elif kind == "most":
                n, label = 0, g[0]
            else:
                n, label = _count_value(g[0]), g[1]
            if n is None:
                continue
            claims.append((kind, _label_status(label), n, 0))
            spans.append(m.span())
    for m in _COUNT_ZH.finditer(_ZH_SAFE_COMPOUND.sub("  ", low)):
        n = _zh_number(m.group(1))
        if n is not None:
            claims.append(("eq", _label_status(m.group(2)), n, 0))
            spans.append(m.span())
    return claims, spans


def _check_counts(low: str, ctx: _Context) -> list[str]:
    issues = []
    claims, _ = count_claims(low)
    for kind, status, n, _ in claims:
        options = []
        for c in ctx.counts:
            total = sum(c.values())
            options.append(c[status] * 2 > total if kind == "most" else
                           c[status] == total - n if kind == "allbut" else c[status] == n)
        if not any(options):
            actual = f"{ctx.counts[0][status]} in all records, {ctx.counts[1][status]} current, " \
                     f"{ctx.counts[2][status]} locations"
            issues.append(f"Count claim ({kind} {n} {status}) does not match the tool results ({actual}): {low!r}")
    return issues


def _ranked(mentions: list[_Mention], ctx: _Context) -> list[tuple[str, int]]:
    """(ID, rank) for inspection IDs; for location IDs only when no inspection ID is named."""
    insp = [(m.id, ctx.rank_of[m.id]) for m in mentions if m.kind == "insp" and ctx.rank_of.get(m.id)]
    if insp or any(m.kind == "insp" for m in mentions):
        return insp
    return [(m.id, ctx.loc_rank[m.id]) for m in mentions if m.kind == "loc" and ctx.loc_rank.get(m.id)]


def _check_order(sentence: str, ctx: _Context) -> list[str]:
    """'most urgent / first / #1 is X' must name the top rank; an explicit ordering must follow the ranks."""
    low = sentence.lower()
    mentions = [m for m in _mentions(sentence, ctx) if not m.ref]
    ranked = _ranked(mentions, ctx)
    issues = []
    top = min((r for r in ctx.rank_of.values() if r), default=0)
    if TOP_CLAIM.search(low) and ranked and ranked[0][1] != top:
        issues.append(f"Order claim: {ranked[0][0]} has rank {ranked[0][1]}, the most urgent has rank {top}: "
                      f"{sentence!r}")
    if ORDER_CLAIM.search(low) and len(ranked) > 1:
        ranks = [r for _, r in ranked]
        if ranks != sorted(ranks):
            issues.append(f"Order claim does not follow the ranks ({', '.join(f'{t}={r}' for t, r in ranked)}): "
                          f"{sentence!r}")
    return issues


def _check_numbered(text: str, ctx: _Context) -> list[str]:
    """Numbered list items (1. … 2. …) that name ranked IDs must follow the ranks."""
    marks = list(_NUMBERED.finditer(text))
    items: list[tuple[int, str]] = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        items.append((int(m.group(1)), text[m.end():end]))
    issues = []
    run: list[tuple[int, str]] = []
    for n, body in items + [(0, "")]:
        if run and n == run[-1][0] + 1:
            run.append((n, body))
            continue
        if len(run) >= 2:
            seq = []
            for _, b in run:
                r = _ranked([m for m in _mentions(b, ctx) if not m.ref], ctx)
                if r:
                    seq.append(r[0])
            ranks = [r for _, r in seq]
            if ranks != sorted(ranks):
                issues.append("Numbered list does not follow the ranks ("
                              + ", ".join(f"{t}={r}" for t, r in seq) + ")")
        run = [(n, body)] if n == 1 else []
    return issues


# ---------------------------------------------------------------- clause splitting
def _split_clauses(sentence: str) -> list[tuple[str, bool]]:
    """(clause, is_question) split at separators outside brackets."""
    depth, level = 0, []
    for ch in sentence:
        if ch in "([{（【":
            depth += 1
        level.append(depth)
        if ch in ")]}）】":
            depth = max(0, depth - 1)
    out, start = [], 0
    for m in _CLAUSE_SEP.finditer(sentence):
        if level[m.start()] > 0:
            continue
        piece = sentence[start:m.start()]
        out.append((piece, m.group() in ("?", "？")))
        start = m.end()
    out.append((sentence[start:], False))
    return [(c, q) for c, q in out if c.strip()]


# ---------------------------------------------------------------- per-sentence checks
@dataclass
class _Unit:
    mentions: list[_Mention]
    claims: _Claims


def _check_id_sentence(sentence: str, ctx: _Context) -> list[str]:
    low = re.sub(r"priority\s*:", "priority ", sentence.lower())
    units: list[_Unit] = []
    pending: list[_Mention] = []
    last: _Unit | None = None  # the unit that following ID-less clauses refer to
    last_status: _Unit | None = None  # the last unit that received a status claim
    open_units: list[_Unit] = []  # units without any status claim yet ("the most urgent item is T02, a Hazard")
    orphan: _Claims | None = None  # status claims before any ID ("Hazards: T02, T05")
    instructing = False
    refs: list[_Mention] = []
    for clause, question in _split_clauses(low):
        ms = _mentions(clause, ctx)
        refs += [m for m in ms if m.ref]
        ms = [m for m in ms if not m.ref]
        stripped = clause.strip()
        imperative = bool(_IMPERATIVE.match(stripped) or _IMPERATIVE_ZH.match(stripped))
        if imperative:
            instructing = True
        elif ms or _COPULA.search(clause):
            instructing = False
        claims = _clause_claims(clause, imperative or instructing, question)
        prio, ranks = priority_claims(clause), rank_claims(clause)
        for m in ms:
            m.prio += prio
            m.ranks += ranks
        if ms:
            if claims.any():
                unit = _Unit(pending + ms, claims)
                pending, last, last_status, open_units = [], unit, unit, []
                units.append(unit)
            elif question or _id_only(clause, ctx):
                owner_locs = {ctx.location_of.get(m.id, "") for m in (last.mentions if last else []) if m.kind == "insp"}
                own = [m for m in ms if m.kind == "loc" and m.id in owner_locs]
                if last is not None and len(own) == len(ms):
                    last.mentions += own  # "…at O2, Floor Opening B, GlobalId …": the inspection's own location
                else:
                    pending += ms
            else:
                last = _Unit(ms, _Claims())
                units.append(last)
                open_units.append(last)
            continue
        targets = pending or (last.mentions if last else [])
        for m in targets:
            m.prio += prio
            m.ranks += ranks
        if not claims.any():
            continue
        if pending or open_units:  # the claim names the status of every not yet labelled ID before it
            for u in open_units:
                u.claims.merge(claims)
            if pending:
                last = _Unit(pending, claims)
                units.append(last)
            last_status, pending, open_units = last, [], []
        elif last:
            last.claims.merge(claims)
            last_status = last
        else:
            orphan = claims
    if pending:  # "Hazards: T02, T05" / "T02 is a Hazard (P1), T05 (P2)": trailing IDs share the last claim
        if last_status is not None:
            last_status.mentions += pending
        else:
            units.append(_Unit(pending, orphan or _Claims()))
    issues = _check_units(units, ctx, sentence)
    issues += _check_references(refs, units, ctx, sentence)
    return issues


def _check_units(units: list[_Unit], ctx: _Context, sentence: str) -> list[str]:
    owned = {ctx.location_of.get(m.id, "") for u in units for m in u.mentions if m.kind == "insp"}
    merged: dict[str, tuple[_Mention, _Claims]] = {}
    for unit in units:
        locs_of_insp = {ctx.location_of.get(m.id, "") for m in unit.mentions if m.kind == "insp"}
        for m in unit.mentions:
            if m.kind == "loc" and m.id in locs_of_insp:
                continue  # the inspection's own location: checked through the inspection ID
            _, acc = merged.setdefault(m.id, (m, _Claims()))
            acc.merge(unit.claims)
            if merged[m.id][0] is not m:
                merged[m.id][0].prio += m.prio
                merged[m.id][0].ranks += m.ranks
    issues = []
    for ident, (m, claims) in merged.items():
        if m.kind == "insp":
            status, level, rank = ctx.status_of[ident], ctx.priority_of.get(ident, "-"), ctx.rank_of.get(ident, 0)
        elif m.kind == "loc" and ident in ctx.loc_status:
            status, level, rank = ctx.loc_status[ident], ctx.loc_priority.get(ident, "-"), ctx.loc_rank.get(ident, 0)
        else:
            if claims.any() or m.prio or m.ranks:
                issues.append(f"Status claimed for {ident} without a check-tool result: {sentence!r}")
            continue
        if status not in claims.labels and not (m.kind == "loc" and ident in owned):
            issues.append(f"Missing status label: {ident} is {status}; the sentence must state '{status}' next to "
                          f"it: {sentence!r}")
        for other in sorted(claims.labels - {status}):
            issues.append(f"Status contradiction: {ident} is {status} but the text says {other}: {sentence!r}")
        if status in claims.negated:
            issues.append(f"Status contradiction: {ident} is {status} but the text negates it: {sentence!r}")
        if claims.benign and status != STATUS_SAFE:
            issues.append(f"Benign claim {claims.benign[0]!r} about {ident} whose status is {status}: {sentence!r}")
        if claims.down and status == STATUS_HAZARD:
            issues.append(f"Downgrade {claims.down[0]!r} of {ident} whose status is Hazard: {sentence!r}")
        for allowed in m.prio:
            if level not in allowed:
                issues.append(f"Priority contradiction: {ident} is {level} but the text implies "
                              f"{'/'.join(sorted(allowed))}: {sentence!r}")
        for n in m.ranks:
            if n != rank:
                issues.append(f"Rank contradiction: {ident} has rank {rank or 'none'} but the text says {n}: "
                              f"{sentence!r}")
    return issues


def _check_references(refs: list[_Mention], units: list[_Unit], ctx: _Context, sentence: str) -> list[str]:
    """'X is superseded by Y': Y must be the record that supersedes a named inspection ID."""
    named = {m.id for u in units for m in u.mentions if m.kind == "insp"}
    issues = []
    for r in refs:
        if named and not any(ctx.superseded_by.get(i) == r.id for i in named):
            issues.append(f"Supersession claim: none of {', '.join(sorted(named))} is superseded by {r.id}: "
                          f"{sentence!r}")
    return issues


def _check_free_sentence(low: str, ctx: _Context, prev: list[_Mention]) -> list[str]:
    """A sentence without IDs: benign / label claims against the scope (or the previous IDs after 'it')."""
    _, spans = count_claims(low)
    text = low
    for s, e in sorted(spans, reverse=True):
        text = text[:s] + " " * (e - s) + text[e:]
    text = re.sub(r"priority\s*:", "priority ", text)
    claims = _Claims()
    prio: list[frozenset] = []
    ranks: list[int] = []
    instructing = False
    for clause, question in _split_clauses(text):
        stripped = clause.strip()
        imperative = bool(_IMPERATIVE.match(stripped) or _IMPERATIVE_ZH.match(stripped))
        instructing = imperative or (instructing and not _COPULA.search(clause))
        claims.merge(_clause_claims(clause, instructing, question))
        prio += priority_claims(clause)
        ranks += rank_claims(clause)
    others = bool(_OTHERS.search(low))
    targets = prev if (prev and _ANAPHOR.search(low) and not SCOPE_WORDS.search(low) and not others) else []
    issues = []
    safe_claim = claims.benign or STATUS_SAFE in claims.labels
    if safe_claim:
        word = claims.benign[0] if claims.benign else "safe"
        if targets:
            for m in targets:
                st = ctx.status_of.get(m.id) or ctx.loc_status.get(m.id)
                if st != STATUS_SAFE:
                    issues.append(f"Benign claim {word!r} about {m.id} whose status is {st or 'not checked'}: {low!r}")
        elif not ctx.scope_safe:
            issues.append(f"Benign claim {word!r} without a Safe ID, while not every current finding is Safe: {low!r}")
    for m in targets:
        st = ctx.status_of.get(m.id) or ctx.loc_status.get(m.id)
        for other in sorted(claims.labels - {st, STATUS_SAFE}):
            issues.append(f"Status contradiction: {m.id} is {st} but the text says {other}: {low!r}")
        if claims.down and st == STATUS_HAZARD:
            issues.append(f"Downgrade {claims.down[0]!r} of {m.id} whose status is Hazard: {low!r}")
    carry = prev if (prev and not others) else []
    for m in carry:
        level = ctx.priority_of.get(m.id) or ctx.loc_priority.get(m.id) or "-"
        rank = ctx.rank_of.get(m.id) or ctx.loc_rank.get(m.id) or 0
        for allowed in prio:
            if level not in allowed:
                issues.append(f"Priority contradiction: {m.id} is {level} but the text implies "
                              f"{'/'.join(sorted(allowed))}: {low!r}")
        for n in ranks:
            if n != rank:
                issues.append(f"Rank contradiction: {m.id} has rank {rank or 'none'} but the text says {n}: {low!r}")
    return issues


def _units_of(sentences: list[str]) -> list[str]:
    """Merge a question with its answer ('Two Hazards? No, none.')."""
    out: list[str] = []
    for s in sentences:
        if out and out[-1].rstrip().endswith(("?", "？")):
            out[-1] = out[-1] + " " + s
        else:
            out.append(s)
    return out


def validate_narrative(narrative: str, findings: list[dict[str, Any]], registry: dict[str, Location],
                       extra_ids: Iterable[str] = (), extra_global_ids: Iterable[str] = (),
                       check_called: bool = True, tool_texts: Iterable[str] = ()) -> GuardrailReport:
    """Validate a narrative against the findings returned by check tools and the registry (SPEC §14.4).

    ``extra_ids`` / ``extra_global_ids`` appear in other tool results (listed records, BIM context):
    mentioning them is grounded, but claiming a status for them is not. ``check_called`` is False
    when the agent called no check tool: then any ID mention or status claim fails. ``tool_texts`` are
    further tool-provided strings whose verbatim quotes are removed before the checks.
    """
    ctx = _context(findings, registry, extra_ids, extra_global_ids)
    quotable = tool_strings(findings) + list(tool_texts)
    text = _prepare(strip_tool_quotes(normalise(narrative), quotable))
    issues: list[str] = _check_numbered(text, ctx)
    sentences = _units_of(split_sentences(text))
    prev: list[_Mention] = []
    for sentence in sentences:
        for g in GUID_TOKEN.findall(sentence):
            if looks_like_guid(g) and g not in ctx.known_guids:
                issues.append(f"Unknown GlobalId {g!r} (not in the registry or tool results)")
        low = sentence.lower()
        sentence_ids = _ids(sentence, ctx)
        issues += [f"Unknown ID {t!r} (not in the registry or tool results)" for t in sentence_ids
                   if t not in ctx.known_ids]
        mentions = [m for m in _mentions(sentence, ctx) if not m.ref]
        if not check_called and (sentence_ids or mentions or benign_claims(low) or any(_labels(low))
                                 or priority_claims(low)):
            issues.append(f"No check tool was called, but the text names IDs or states a condition: {sentence!r}")
            continue
        issues += _check_counts(low, ctx) + _check_order(sentence, ctx)
        if mentions:
            issues += _check_id_sentence(sentence, ctx)
            prev = mentions
        else:
            issues += _check_free_sentence(low, ctx, prev)
    issues = list(dict.fromkeys(issues))
    return GuardrailReport(passed=not issues, issues=issues, sentences_checked=len(sentences))
