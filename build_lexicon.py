#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
בונה את aramaic-lexicon.json ממנווטים ומסוגיות התפילין על הדף,
ומתיקיית incoming/ (תרגומים חדשים של מורה / הייצוא מהקופסה הצהובה).

לא משנה את קוד שני הפרויקטים. להרצה:

    python3 build_lexicon.py

אפשר גם:

    python3 build_lexicon.py --menavtim /path/to/menavtim \\
        --sugyot /path/to/sugyot-tefillin-al-hadaf \\
        --incoming ./incoming --out ./aramaic-lexicon.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_MENAVTIM = Path("/workspace/menavtim")
DEFAULT_SUGYOT = Path("/workspace/sugyot-tefillin-al-hadaf")

NIQQUD_RE = re.compile(r"[\u0591-\u05C7]")
FINALS = str.maketrans({"ך": "כ", "ם": "מ", "ן": "נ", "ף": "פ", "ץ": "צ"})
PREFIX_LETTERS = "ודבכלמשה"
# סיומות נפוצות שעוזרות לשייך צורה לערך (לא מקצרים אותן כתחילית)
KNOWN_SUFFIXES = ("נא", "ינן", "תון", "הו", "הן", "יה", "יך", "ין", "אן")

# מילים חד־משמעיות שאסור לפרק לתחילית+יתר קצר (שוקא ≠ ש+ו+קא)
PROTECT_HEADWORDS = True

# זוגות תרגום שנחשבים ניסוח שונה, לא מחלוקת משמעות
SYNONYM_PAIRS = {
    frozenset({"איש", "אדם"}),
    frozenset({"איפה", "היכן"}),
    frozenset({"ישב", "יושב"}),
    frozenset({"יש", "ויש"}),
    frozenset({"אמר", "שאמר"}),
    frozenset({"שם", "משם"}),
    frozenset({"כל", "כול"}),
    frozenset({"בן", "הבן"}),
    frozenset({"אם", "האם"}),
}

# הומוגרפים שיש לפצל לערכים נפרדים (אותו כתיב בלי ניקוד, משמעות אחרת)
# key → רשימת כללי שיוך לפי מקור / תרגום / ניקוד
HOMOGRAPH_SPLITS = {
    "אימא": [
        {
            "id": "אימא-אם",
            "match_he": ("אם",),
            "match_source": ("menavtim",),
            "match_voc": ("אִימָּא", "אִמָּא"),
            "note": "אִימָּא — אם, מילה ארמית שנכנסה לעברית (מנווטים).",
        },
        {
            "id": "אימא-שמא-תאמר",
            "match_he": ("שמא תאמר", "שמא תאמר"),
            "match_source": ("sugyot", "incoming"),
            "match_voc": ("אֵימָא", "וְאֵימָא"),
            "note": "אֵימָא / וְאֵימָא — נוסחת הגמרא ״שמא תאמר״, לא ״אם״.",
        },
    ],
}

# איות חלופי ידוע שאינו מתקבל מכללי תחילית/סיומת
VARIANT_MAP = {
    "אמא": "אימא-אם",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def strip_niqqud(s: str) -> str:
    return NIQQUD_RE.sub("", s or "")


def letters_only(s: str) -> str:
    return "".join(ch for ch in strip_niqqud(s) if "א" <= ch <= "ת")


def norm_key(s: str) -> str:
    """מפתח ללא ניקוד, אותיות סופיות מקופלות, רווחים מצומצמים."""
    parts = []
    for word in re.split(r"\s+", strip_niqqud(s or "").strip()):
        w = "".join(ch for ch in word if "א" <= ch <= "ת")
        if w:
            parts.append(w.translate(FINALS))
    return " ".join(parts)


def norm_he(s: str) -> str:
    t = re.sub(r"\s+", " ", (s or "").strip())
    t = t.replace("־", " ").strip()
    return t


def he_core(s: str) -> str:
    t = norm_he(s)
    # הורדת ו׳ החיבור בלבד; אין להוריד ש׳ (״של לאו״, ״שמא תאמר״)
    if t.startswith("ו") and len(t) > 1 and not t.startswith("וו"):
        t = t[1:]
    return t


def translations_compatible(a: str, b: str) -> str:
    """'same' | 'synonym' | 'conflict'"""
    a, b = norm_he(a), norm_he(b)
    if not a or not b:
        return "same"
    if a == b:
        return "same"
    if he_core(a) == he_core(b):
        return "synonym"
    # ש׳ הזיקה המצטרפת למילה אחת: שמתמעטת / מתמעטת
    if a == "ש" + b or b == "ש" + a:
        return "synonym"
    def as_words(s):
        return set(s.split())
    wa, wb = as_words(a), as_words(b)
    if (wa and wa <= wb or wb and wb <= wa) and min(len(a), len(b)) >= 3:
        return "synonym"
    pair = frozenset({he_core(a), he_core(b)})
    if pair in SYNONYM_PAIRS:
        return "synonym"
    # אותה מילה עם ה׳ הידיעה
    if he_core(a).lstrip("ה") == he_core(b).lstrip("ה"):
        return "synonym"
    return "conflict"


# ---------------------------------------------------------------------------
# קריאת מקורות
# ---------------------------------------------------------------------------

def parse_ts_letter_objects(text: str) -> list[dict]:
    out = []
    for raw in re.findall(r"\{[^{}]*ch:\s*'[^']+'[^{}]*\}", text):
        def field(name):
            m = re.search(rf"{name}:\s*'((?:\\'|[^'])*)'", raw)
            return m.group(1) if m else None

        ch = field("ch")
        if not ch:
            continue
        out.append({
            "ch": ch,
            "voc": field("voc"),
            "name": field("name") or "",
            "hint": field("hint"),
            "same": bool(re.search(r"same:\s*true", raw)),
        })
    return out


def collect_menavtim(root: Path) -> tuple[list[dict], dict]:
    letters_path = root / "app/src/data/letters.ts"
    if not letters_path.is_file():
        raise FileNotFoundError(f"לא נמצא {letters_path}")
    letters = parse_ts_letter_objects(letters_path.read_text(encoding="utf-8"))
    records = []
    for item in letters:
        records.append({
            "surface": item["ch"],
            "vocalized": item.get("voc") or "",
            "he": item["name"],
            "source": "menavtim",
            "kind": "lemma",
            "hint": item.get("hint") or "",
            "same_as_hebrew": item.get("same") or False,
            "origin": "menavtim:letters.ts",
            "credit": None,
        })

    extra_stats = {"surfaces": 0, "prefixed": 0, "other": 0, "already_lemma": 0}
    lemma_keys = {norm_key(r["surface"]) for r in records}
    extra_files = {
        "units.ts": ["word", "phrase", "correctWord", "letter"],
        "prototypeContent.ts": ["word", "phrase", "correctWord", "letter"],
        "escapeRoomsData.ts": ["word", "phrase", "correctWord", "letter"],
    }
    seen = set()
    for fn, fields in extra_files.items():
        path = root / "app/src/data" / fn
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for field in fields:
            for val in re.findall(rf"{field}\s*[:=]\s*['\"]([^'\"]+)['\"]", text):
                key = norm_key(val)
                if not key or (key, val) in seen:
                    continue
                seen.add((key, val))
                extra_stats["surfaces"] += 1
                if key in lemma_keys:
                    extra_stats["already_lemma"] += 1
                    # שמירת צורה מנוקדת לערך הקיים
                    records.append({
                        "surface": val,
                        "vocalized": val if NIQQUD_RE.search(val) else "",
                        "he": "",
                        "source": "menavtim",
                        "kind": "form",
                        "hint": "",
                        "same_as_hebrew": False,
                        "origin": f"menavtim:{fn}:{field}",
                        "credit": None,
                    })
                    continue
                # תחילית של ערך קיים?
                pref = prefix_of_known(key, lemma_keys)
                kind = "prefixed" if pref else "form"
                if pref:
                    extra_stats["prefixed"] += 1
                else:
                    extra_stats["other"] += 1
                records.append({
                    "surface": val,
                    "vocalized": val if NIQQUD_RE.search(val) else "",
                    "he": "",
                    "source": "menavtim",
                    "kind": kind,
                    "hint": "",
                    "same_as_hebrew": False,
                    "origin": f"menavtim:{fn}:{field}",
                    "credit": None,
                    "prefix": pref[0] if pref else "",
                    "base_key": pref[1] if pref else "",
                })
    return records, {"letters": len(letters), "extra": extra_stats}


def prefix_of_known(key: str, lemma_keys: set[str], max_n: int = 2):
    """אם key הוא תחיליות + ערך קיים, מחזיר (prefix, base). הישארות הארוכה ביותר."""
    if " " in key:
        return None
    if key in lemma_keys:
        return None
    if key in {"ההוא", "ההיא"}:
        return None
    best = None
    for n in range(1, min(max_n, len(key) - 1) + 1):
        pref, rest = key[:n], key[n:]
        if not all(c in PREFIX_LETTERS for c in pref):
            break
        if rest in lemma_keys:
            best = (pref, rest)
    return best


def collect_sugyot(root: Path) -> tuple[list[dict], dict]:
    records = []
    stats = {
        "dictionary_lemmas": 0,
        "dictionary_phrases": 0,
        "lexicon_tokens": 0,
        "lexicon_unique_surfaces": 0,
        "literal": 0,
        "aramaic_quiz": 0,
        "gloss_overrides": 0,
    }
    credit_stein = "steinsaltz-sefaria"

    dict_path = root / "data/dictionary.json"
    data = json.loads(dict_path.read_text(encoding="utf-8"))
    for lemma in data.get("lemmas") or []:
        stats["dictionary_lemmas"] += 1
        records.append({
            "surface": lemma.get("lemma") or lemma.get("id") or "",
            "vocalized": lemma.get("lemma") or "",
            "he": (lemma.get("gloss_he") or "").strip(),
            "source": "sugyot",
            "kind": "lemma",
            "hint": "",
            "same_as_hebrew": False,
            "origin": "sugyot:dictionary.json",
            "credit": credit_stein,
            "lemma_id": lemma.get("id") or "",
            "root": lemma.get("root") or "",
        })
        for ph in lemma.get("phrases") or []:
            stats["dictionary_phrases"] += 1
            ar = ph.get("ar") or ""
            records.append({
                "surface": ar,
                "vocalized": "",
                "he": (ph.get("gloss_he") or "").strip(),
                "source": "sugyot",
                "kind": "phrase",
                "hint": "",
                "same_as_hebrew": False,
                "origin": "sugyot:dictionary.json:phrase",
                "credit": credit_stein,
                "lemma_id": lemma.get("id") or "",
            })

    lex_path = root / "data/lexicon.js"
    lex_text = lex_path.read_text(encoding="utf-8")
    m = re.search(r"window\.LEXICON\s*=\s*(\{.*\});", lex_text)
    if not m:
        raise ValueError("לא ניתן לקרוא את window.LEXICON מ-data/lexicon.js")
    lex = json.loads(m.group(1))
    surfaces = set()
    for sid, pack in (lex.get("sugyot") or {}).items():
        for tok in pack.get("tokens") or []:
            stats["lexicon_tokens"] += 1
            surf = tok.get("surface") or ""
            surfaces.add(norm_key(surf))
            records.append({
                "surface": surf,
                "vocalized": surf if NIQQUD_RE.search(surf) else "",
                "he": (tok.get("ctxGloss") or "").strip(),
                "source": "sugyot",
                "kind": "token",
                "hint": (tok.get("prefixNote") or "").strip(),
                "same_as_hebrew": False,
                "origin": f"sugyot:lexicon.js:{sid}",
                "credit": credit_stein,
                "lemma_id": tok.get("lemmaId") or "",
                "example": f"סוגיא {sid}",
                "prefix": tok.get("prefix") or "",
            })
    stats["lexicon_unique_surfaces"] = len(surfaces)

    html_path = root / "index.html"
    html = html_path.read_text(encoding="utf-8")
    lit_start = html.find("const LITERAL = [")
    if lit_start < 0:
        raise ValueError("לא נמצא LITERAL ב-index.html")
    lit_end = html.find("\n];", lit_start)
    for ar, he in re.findall(r'\{ ar: "([^"]+)", he: "([^"]+)" \}', html[lit_start:lit_end + 3]):
        stats["literal"] += 1
        kind = "phrase" if " " in ar.strip() or len(norm_key(ar).split()) > 1 else "literal"
        records.append({
            "surface": ar,
            "vocalized": ar if NIQQUD_RE.search(ar) else "",
            "he": he,
            "source": "sugyot",
            "kind": kind,
            "hint": "",
            "same_as_hebrew": False,
            "origin": "sugyot:index.html:LITERAL",
            "credit": credit_stein,
        })

    arma_m = re.search(r"let ARAMAIC = \{", html)
    if arma_m:
        i = html.find("{", arma_m.start())
        depth = 0
        end = None
        for j in range(i, len(html)):
            if html[j] == "{":
                depth += 1
            elif html[j] == "}":
                depth -= 1
                if depth == 0:
                    end = j + 1
                    break
        if end:
            block = html[arma_m.start():end]
            for ar, he in re.findall(r'\{ ar: "([^"]+)", he: "([^"]+)" \}', block):
                stats["aramaic_quiz"] += 1
                kind = "phrase" if " " in ar.strip() or len(norm_key(ar).split()) > 1 else "quiz"
                records.append({
                    "surface": ar,
                    "vocalized": ar if NIQQUD_RE.search(ar) else "",
                    "he": he,
                    "source": "sugyot",
                    "kind": kind,
                    "hint": "",
                    "same_as_hebrew": False,
                    "origin": "sugyot:index.html:ARAMAIC",
                    "credit": credit_stein,
                })

    overrides_path = root / "data/gloss-overrides.json"
    if overrides_path.is_file():
        try:
            ov = json.loads(overrides_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            ov = {}
        items = ov.get("items") or {}
        for k, he in items.items():
            if not k or not str(he).strip():
                continue
            stats["gloss_overrides"] += 1
            records.append({
                "surface": k,
                "vocalized": "",
                "he": str(he).strip(),
                "source": "sugyot",
                "kind": "override",
                "hint": "",
                "same_as_hebrew": False,
                "origin": "sugyot:gloss-overrides.json",
                "credit": credit_stein,
            })

    return records, stats


def iter_incoming_items(obj, origin: str):
    """מקבל כמה צורות ייצוא: {items:{key:he}} או {items:[{surface,he}]} או {wordDict:{}}."""
    if obj is None:
        return
    if isinstance(obj, list):
        for item in obj:
            yield from iter_incoming_items(item, origin)
        return
    if not isinstance(obj, dict):
        return
    # wordDict / items as map
    for key in ("items", "wordDict", "dict"):
        val = obj.get(key)
        if isinstance(val, dict) and val and all(isinstance(v, (str, int)) or v is None for v in val.values()):
            for k, he in val.items():
                if k and str(he or "").strip():
                    yield k, "", str(he).strip(), origin
            return
        if isinstance(val, list):
            for item in val:
                if not isinstance(item, dict):
                    continue
                surf = item.get("surface") or item.get("ar") or item.get("key") or item.get("ch") or ""
                he = item.get("he") or item.get("name") or item.get("translation") or item.get("gloss") or ""
                voc = item.get("vocalized") or item.get("voc") or ""
                if surf and str(he).strip():
                    yield surf, voc, str(he).strip(), origin
            return
    # single item
    surf = obj.get("surface") or obj.get("ar") or obj.get("key") or obj.get("ch")
    he = obj.get("he") or obj.get("name") or obj.get("translation")
    if surf and he:
        yield surf, obj.get("vocalized") or obj.get("voc") or "", str(he).strip(), origin


def collect_incoming(folder: Path) -> tuple[list[dict], dict]:
    records = []
    files = 0
    if not folder.is_dir():
        return records, {"files": 0, "items": 0}
    for path in sorted(folder.glob("*.json")):
        if path.name.startswith("."):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            print(f"אזהרה: לא ניתן לקרוא את {path.name}: {e}", file=sys.stderr)
            continue
        files += 1
        origin = f"incoming:{path.name}"
        for surf, voc, he, orig in iter_incoming_items(data, origin):
            records.append({
                "surface": surf,
                "vocalized": voc or (surf if NIQQUD_RE.search(surf) else ""),
                "he": he,
                "source": "incoming",
                "kind": "teacher",
                "hint": "",
                "same_as_hebrew": False,
                "origin": orig,
                "credit": None,
            })
    return records, {"files": files, "items": len(records)}


# ---------------------------------------------------------------------------
# מיזוג לערכים
# ---------------------------------------------------------------------------

def is_phrase_key(key: str) -> bool:
    return " " in key


def designated_lemma_keys(records: list[dict]) -> set[str]:
    keys = set()
    for r in records:
        if r["kind"] == "lemma" and r.get("he"):
            k = norm_key(r["surface"])
            if k and not is_phrase_key(k):
                keys.add(k)
        # menavtim letters always lemmas even if same-as-hebrew
        if r["origin"] == "menavtim:letters.ts":
            k = norm_key(r["surface"])
            if k:
                keys.add(k)
        if r.get("lemma_id"):
            k = norm_key(r["lemma_id"])
            if k and not is_phrase_key(k):
                keys.add(k)
    return keys


def resolved_homograph_id(key: str, rec: dict) -> str | None:
    rules = HOMOGRAPH_SPLITS.get(key)
    if not rules:
        return None
    he = norm_he(rec.get("he") or "")
    voc = rec.get("vocalized") or ""
    src = rec.get("source") or ""
    scores = []
    for rule in rules:
        score = 0
        if he and any(he == norm_he(h) or norm_he(h) in he or he in norm_he(h) for h in rule.get("match_he") or []):
            score += 3
        if src in (rule.get("match_source") or ()):
            score += 2
        if voc and any(v in voc or voc in v for v in rule.get("match_voc") or []):
            score += 3
        scores.append((score, rule["id"]))
    scores.sort(reverse=True)
    if scores and scores[0][0] >= 3:
        return scores[0][1]
    # ברירת מחדל: לפי מקור
    if scores:
        # אם אין התאמה ברורה, לא כופים
        if scores[0][0] > 0:
            return scores[0][1]
    return None


def suffix_of_known(key: str, lemma_keys: set[str]):
    if " " in key:
        return None
    for suf in KNOWN_SUFFIXES:
        if key.endswith(suf) and len(key) > len(suf) + 1:
            base = key[:-len(suf)]
            if base in lemma_keys:
                return (base, suf)
    return None


def attach_target(key: str, rec: dict, lemma_keys: set[str]) -> tuple[str, str]:
    """מחזיר (entry_id_key, form_kind) — לא כולל פיצול הומוגרף."""
    if key in VARIANT_MAP:
        return VARIANT_MAP[key], "variant"
    if is_phrase_key(key):
        return key, "phrase"
    if key in lemma_keys:
        return key, "lemma"
    # אם אפשר גם תחילית וגם סיומת (בָּעֵינָא = בעי+נא, לא ב+עינא) — הסיומת עדיפה
    suf = suffix_of_known(key, lemma_keys)
    pref = prefix_of_known(key, lemma_keys)
    if suf and pref:
        return suf[0], "inflected"
    if suf:
        return suf[0], "inflected"
    if pref:
        return pref[1], "prefixed"
    # סיומת א׳ יידוע, רק אם המילה עצמה אינה ערך ראשי
    if key.endswith("א") and len(key) > 2 and key[:-1] in lemma_keys:
        return key[:-1], "determined"
    if (key + "א") in lemma_keys:
        return key + "א", "absolute"
    return key, rec["kind"] if rec["kind"] in {"lemma", "phrase", "form", "teacher"} else "form"


def build_entries(records: list[dict]) -> tuple[list[dict], list[dict], dict]:
    lemma_keys = designated_lemma_keys(records)
    # שלב ראשון: שיוך כל רשומה
    buckets: dict[str, list[dict]] = defaultdict(list)
    assignment = []
    for rec in records:
        key = norm_key(rec["surface"])
        if not key:
            continue
        hid = resolved_homograph_id(key, rec)
        target, form_kind = attach_target(key, rec, lemma_keys)
        # תחיליות של הומוגרף (ואימא) מתנקזות לערך הנכון לפי מקור/תרגום
        if target in HOMOGRAPH_SPLITS and not hid:
            hid = resolved_homograph_id(target, rec)
            if not hid:
                hid = "אימא-שמא-תאמר" if rec.get("source") in {"sugyot", "incoming"} else "אימא-אם"
        entry_id = hid or target
        if hid and form_kind == "lemma" and norm_key(rec["surface"]) in HOMOGRAPH_SPLITS:
            form_kind = "lemma"
        rec = dict(rec)
        rec["_key"] = key
        rec["_form_kind"] = form_kind
        rec["_entry_id"] = entry_id
        buckets[entry_id].append(rec)
        assignment.append(rec)

    # מיזוג ערכי־יסוד X ו־Xא כשהתרגומים תואמים (בר / ברא = בן)
    def lemma_hes(recs):
        return [norm_he(r.get("he") or "") for r in recs if r.get("he") and r["_form_kind"] == "lemma"]

    determined_merges = {}
    for eid in list(buckets):
        if " " in eid or eid in VARIANT_MAP.values():
            continue
        if eid.endswith("א") and len(eid) > 2 and eid[:-1] in buckets:
            short = eid[:-1]
            hes_a, hes_b = lemma_hes(buckets[eid]), lemma_hes(buckets[short])
            compatible = True
            if hes_a and hes_b:
                compatible = all(translations_compatible(a, b) != "conflict" for a in hes_a for b in hes_b)
            if compatible:
                determined_merges[eid] = short
    for long, short in determined_merges.items():
        for r in buckets[long]:
            if r["_form_kind"] == "lemma" and r["_key"] == long:
                r["_form_kind"] = "determined"
            r["_entry_id"] = short
            buckets[short].append(r)
        del buckets[long]

    entries = []
    conflicts = []
    for entry_id, recs in buckets.items():
        sources = sorted({r["source"] for r in recs if r["source"] != "incoming"} or {r["source"] for r in recs})
        if "incoming" in {r["source"] for r in recs} and "incoming" not in sources:
            sources.append("incoming")
            sources.sort()

        vocalized = []
        seen_voc = set()
        other_voc, own_voc = set(), set()
        for key_h, rules in HOMOGRAPH_SPLITS.items():
            for rule in rules:
                if rule["id"] == entry_id:
                    own_voc.update(rule.get("match_voc") or [])
                elif any(r0["id"] == entry_id for r0 in rules):
                    other_voc.update(rule.get("match_voc") or [])
        for r in recs:
            v = (r.get("vocalized") or "").strip()
            if not v or not NIQQUD_RE.search(v) or v in seen_voc:
                continue
            if other_voc and any(ov in v or v in ov for ov in other_voc) and not any(ov in v or v in ov for ov in own_voc):
                continue
            seen_voc.add(v)
            vocalized.append(v)

        # תרגומים לערך עצמו: רק מרשומות של הצורה היסודית, לא מתחיליות/ביטויים
        LEMMA_KINDS = {"lemma", "literal", "quiz", "override", "teacher", "variant", "determined", "absolute"}
        trans_map: dict[str, dict] = {}
        for r in recs:
            he = norm_he(r.get("he") or "")
            if not he:
                continue
            kind = r["_form_kind"]
            same_head = r["_key"] == entry_id or r["_key"] == (recs[0]["_entry_id"]) or (
                entry_id.startswith(r["_key"] + "-") and r["_key"] in HOMOGRAPH_SPLITS
            )
            # תרגום של תחילית/ביטוי נשאר על הצורה, לא על הערך
            if kind in {"prefixed", "phrase", "token"} and not same_head:
                continue
            if kind not in LEMMA_KINDS and not same_head:
                continue
            if he not in trans_map:
                trans_map[he] = {
                    "he": he,
                    "sources": [],
                    "origins": [],
                }
            if r["source"] not in trans_map[he]["sources"]:
                trans_map[he]["sources"].append(r["source"])
            if r["origin"] not in trans_map[he]["origins"]:
                trans_map[he]["origins"].append(r["origin"])

        translations = list(trans_map.values())
        for t in translations:
            t["sources"].sort()
            del t["origins"]

        conflict = False
        conflict_hard = False
        conflict_note = ""
        hes = [t["he"] for t in translations]
        if len(hes) > 1:
            kinds = set()
            for i in range(len(hes)):
                for j in range(i + 1, len(hes)):
                    kinds.add(translations_compatible(hes[i], hes[j]))
            if "conflict" in kinds:
                conflict = True
                conflict_hard = True
                conflict_note = "תרגומים שונים בין המקורות: " + " / ".join(hes)
            elif "synonym" in kinds:
                conflict = True
                conflict_hard = False
                conflict_note = "אותה משמעות בניסוח שונה: " + " / ".join(hes)

        # הומוגרף
        homo_group = None
        homo_note = ""
        if entry_id in {r["id"] for rules in HOMOGRAPH_SPLITS.values() for r in rules}:
            for key, rules in HOMOGRAPH_SPLITS.items():
                for rule in rules:
                    if rule["id"] == entry_id:
                        homo_group = key
                        homo_note = rule.get("note") or ""
        if homo_note:
            # הערה על הומוגרף, גם כשיש תרגום אחד בערך הזה
            if not conflict_note:
                conflict_note = homo_note
            else:
                conflict_note = homo_note + " " + conflict_note

        forms = []
        seen_forms = set()
        for r in recs:
            fk = r["_key"]
            voc = (r.get("vocalized") or "").strip()
            sig = (fk, voc, r["_form_kind"])
            if sig in seen_forms:
                continue
            seen_forms.add(sig)
            form = {
                "key": fk,
                "kind": r["_form_kind"],
                "sources": [r["source"]],
            }
            if voc and NIQQUD_RE.search(voc):
                if other_voc and any(ov in voc or voc in ov for ov in other_voc) and not any(ov in voc or voc in ov for ov in own_voc):
                    voc = ""
                else:
                    form["vocalized"] = voc
            if r.get("prefix"):
                form["prefix"] = r["prefix"]
            if r.get("he") and r["_form_kind"] in {"phrase", "prefixed", "token"}:
                form["he"] = norm_he(r["he"])
            forms.append(form)
        # מיזוג sources של אותה צורה
        merged_forms = {}
        for f in forms:
            k = (f["key"], f.get("vocalized", ""), f["kind"])
            if k not in merged_forms:
                merged_forms[k] = f
            else:
                for s in f["sources"]:
                    if s not in merged_forms[k]["sources"]:
                        merged_forms[k]["sources"].append(s)
        forms = list(merged_forms.values())
        forms.sort(key=lambda f: (0 if f["kind"] == "lemma" else 1, f["key"], f.get("vocalized") or ""))

        hints = []
        for r in recs:
            if r.get("hint") and r["hint"] not in hints:
                hints.append(r["hint"])
        examples = []
        for r in recs:
            if r.get("example") and r["example"] not in examples:
                examples.append(r["example"])

        same = any(r.get("same_as_hebrew") for r in recs)
        credits = sorted({r["credit"] for r in recs if r.get("credit")})
        typ = "phrase" if is_phrase_key(entry_id.split("-")[0] if not entry_id.startswith("אימא-") else "x") and " " in (recs[0]["_key"]) else "word"
        if all(is_phrase_key(r["_key"]) for r in recs):
            typ = "phrase"

        display_key = recs[0]["_key"]
        # מפתח קנוני: אם זה הומוגרף — המפתח המשותף; אחרת ה-id
        if homo_group:
            display_key = homo_group
        elif entry_id in lemma_keys or not is_phrase_key(entry_id):
            display_key = entry_id if " " not in entry_id or typ == "phrase" else display_key
            if typ != "phrase":
                display_key = entry_id

        entry = {
            "id": entry_id,
            "key": display_key,
            "type": typ,
            "vocalized": vocalized,
            "translations": translations,
            "forms": forms,
            "sources": sources,
        }
        if conflict:
            entry["translation_conflict"] = True
            entry["conflict_hard"] = bool(conflict_hard)
            entry["conflict_note"] = conflict_note
        elif homo_group and conflict_note:
            entry["conflict_note"] = conflict_note
        if homo_group:
            entry["homograph_group"] = homo_group
        if hints:
            entry["hint"] = hints[0]
        if examples:
            entry["examples"] = examples[:4]
        if same:
            entry["same_as_hebrew"] = True
        if credits:
            entry["credit"] = credits

        # see_also: אותה משפחה (אמר / אמרי / אמרו)
        entries.append(entry)
        if conflict or homo_group:
            conflicts.append({
                "id": entry_id,
                "key": display_key,
                "translations": hes,
                "note": conflict_note,
                "sources": sources,
                "hard": bool(conflict_hard) or bool(homo_group),
                "homograph": bool(homo_group),
            })

    # see_also קל: ערכים שחולקים תחילת מפתח של שורש קצר או listed
    by_key = {e["id"]: e for e in entries}
    # קשרים ידניים למשפחות ברורות
    families = [
        ["אמר", "אמרי", "אמרת", "אמרה", "אמרו", "אמרינן", "אמרתון"],
        ["בר", "ברא", "ברתא"],
        ["הוא", "היא", "ההוא", "ההיא"],
        ["תנא", "תניא", "תנו רבנן"],
        ["איכא", "אית"],
    ]
    for fam in families:
        present = [k for k in fam if k in by_key]
        for k in present:
            others = [x for x in present if x != k]
            if others:
                by_key[k]["see_also"] = others

    # מיון: קודם מילים, לפי מפתח עברי
    def sort_key(e):
        return (0 if e["type"] == "word" else 1, e["key"], e["id"])

    entries.sort(key=sort_key)
    conflicts.sort(key=lambda c: (not c["hard"], c["key"]))
    return entries, conflicts, {"lemmas_considered": len(lemma_keys), "buckets": len(buckets)}


def summarize(entries, men_stats, sug_stats, inc_stats, conflicts, men_n, sug_n, overlap):
    words = sum(1 for e in entries if e["type"] == "word")
    phrases = sum(1 for e in entries if e["type"] == "phrase")
    both = sum(1 for e in entries if set(e["sources"]) >= {"menavtim", "sugyot"})
    only_m = sum(1 for e in entries if e["sources"] == ["menavtim"])
    only_s = sum(1 for e in entries if "sugyot" in e["sources"] and "menavtim" not in e["sources"])
    with_inc = sum(1 for e in entries if "incoming" in e["sources"])
    return {
        "menavtim": {
            "lemmas_in_letters": men_stats["letters"],
            "extra_surfaces_scanned": men_stats["extra"]["surfaces"],
            "extra_already_in_letters": men_stats["extra"]["already_lemma"],
            "extra_prefixed_forms": men_stats["extra"]["prefixed"],
            "extra_other": men_stats["extra"]["other"],
            "records": men_n,
        },
        "sugyot": {
            "dictionary_lemmas": sug_stats["dictionary_lemmas"],
            "dictionary_phrases": sug_stats["dictionary_phrases"],
            "lexicon_tokens": sug_stats["lexicon_tokens"],
            "lexicon_unique_surfaces": sug_stats["lexicon_unique_surfaces"],
            "literal_pairs": sug_stats["literal"],
            "aramaic_quiz_pairs": sug_stats["aramaic_quiz"],
            "gloss_overrides": sug_stats["gloss_overrides"],
            "records": sug_n,
        },
        "incoming": inc_stats,
        "overlap_exact_headword_keys": overlap,
        "final": {
            "entries": len(entries),
            "words": words,
            "phrases": phrases,
            "in_both_projects": both,
            "menavtim_only": only_m,
            "sugyot_only": only_s,
            "with_incoming": with_inc,
            "translation_conflicts": len(conflicts),
            "hard_conflicts": sum(1 for c in conflicts if c["hard"]),
        },
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="בניית מאגר מילים ארמי מאוחד")
    ap.add_argument("--menavtim", type=Path, default=DEFAULT_MENAVTIM)
    ap.add_argument("--sugyot", type=Path, default=DEFAULT_SUGYOT)
    ap.add_argument("--incoming", type=Path, default=HERE / "incoming")
    ap.add_argument("--out", type=Path, default=HERE / "aramaic-lexicon.json")
    args = ap.parse_args(argv)

    men_recs, men_stats = collect_menavtim(args.menavtim)
    sug_recs, sug_stats = collect_sugyot(args.sugyot)
    inc_recs, inc_stats = collect_incoming(args.incoming)

    men_keys = {norm_key(r["surface"]) for r in men_recs if r["kind"] == "lemma" and r["origin"].endswith("letters.ts")}
    sug_head = set()
    for r in sug_recs:
        if r["kind"] == "lemma" and r.get("he") is not None:
            k = norm_key(r["surface"] if r["surface"] else r.get("lemma_id") or "")
            # dictionary id also
            if r.get("lemma_id"):
                sug_head.add(norm_key(r["lemma_id"]))
            if k:
                sug_head.add(k)
    overlap = sorted(men_keys & sug_head)

    all_recs = men_recs + sug_recs + inc_recs
    entries, conflicts, _merge = build_entries(all_recs)
    counts = summarize(entries, men_stats, sug_stats, inc_stats, conflicts, len(men_recs), len(sug_recs), overlap)

    doc = {
        "version": 1,
        "generated": now_iso(),
        "license": "CC-BY-NC",
        "credit": (
            "חלק מהתרגומים מבוססים על ביאור שטיינזלץ, תלמוד מהדורת ויליאם דוידסון (ספריא), "
            "CC-BY-NC. ערכים ממנווטים הם לקסיקון לימודי נפרד. תרגום שנכתב ביד או בקופסה הצהובה "
            "גובר כשמוסיפים אותו דרך incoming/."
        ),
        "description": (
            "מאגר מילים ארמי מאוחד, לשימור ידע בין פרויקטים. ערך אחד לכל ערך־יסוד (lemma) "
            "או ביטוי. צורות עם תחיליות וסיומות משויכות לערך. תרגומים חדשים נכנסים דרך incoming/ "
            "בלי לשנות את קוד הפרויקטים."
        ),
        "counts": counts,
        "conflicts": conflicts,
        "entries": entries,
    }
    args.out.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"נכתב {args.out} — {counts['final']['entries']} ערכים "
          f"({counts['final']['words']} מילים, {counts['final']['phrases']} ביטויים)")
    print(f"חפיפה במפתחות ראשיים: {len(overlap)} | קונפליקטים: {counts['final']['translation_conflicts']} "
          f"(מתוכם קשים: {counts['final']['hard_conflicts']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
