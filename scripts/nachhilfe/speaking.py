"""Deterministic core of /nachhilfe-speaking-external.

The learner practises speaking with an outside voice assistant (ChatGPT voice):
for each word they build three sentences of their own, the assistant corrects
them, and the corrected sentences are repeated aloud until they feel automatic -
a growing list of sentence templates to reuse in real conversations.

The assistant keeps no memory between sessions and cannot write to this
database, so the code does the parts that must not drift:

* which words to practise (weak, rarely spoken, mixed nouns and verbs);
* the exact prompt the learner pastes into the assistant, with the report
  format and the fixed lists of statuses and error types;
* checking the report the learner pastes back (every sentence accounted for,
  only known words and labels), and the numbers shown in `/nachhilfe-status`.

Nothing in this module reads or writes files or touches FSRS state: speaking
practice never changes a card's review schedule. `cli.py` does the persistence.
"""
from __future__ import annotations

import json
import random
import re
import uuid
from datetime import date

DEFAULT_COUNT = 5
SENTENCES_PER_WORD = 2  # sentences the learner builds per word before any correction
MODEL_SENTENCES = 2  # new sentences the assistant makes with the word, which the learner repeats too
REPETITIONS = 3  # each corrected sentence is said aloud: slowly, naturally, from memory
RECENT_DAYS = 3  # a word practised this recently is ranked lower
MAX_MINUTES = 180

FINISH_KEYWORD = "Закончили"  # "we are done": ends the learner's turn to build sentences
HELP_KEYWORD = "Пример"  # "example": the assistant gives one sample sentence
REPORT_KEYWORD = "JSON"  # typed in text chat after the practice: the assistant prints the report

# What happened to one sentence the learner made.
STATUSES = ("accepted", "corrected", "word_not_usable", "model_used")
# `corrected` holds the sentence the learner went on to repeat for these:
NEEDS_CORRECTED = ("corrected", "model_used")

# A small fixed list, so mistakes can be counted across sessions.
ERROR_TYPES = (
    "article", "case", "adjective_ending", "word_order", "verb_form", "tense",
    "preposition", "reflexive", "plural", "vocabulary", "pronunciation", "other",
)
RECALL_RESULTS = ("ok", "hesitated", "failed")

_ARTICLE = re.compile(r"^(der|die|das)\s+", re.IGNORECASE)
_SEPARABLE = (
    "zurück", "weiter", "heraus", "hinzu", "voraus", "zusammen", "fest", "ein", "aus", "auf",
    "ab", "an", "vor", "mit", "nach", "zu", "um", "weg", "hin", "her", "los", "dar", "durch",
)


# --------------------------------------------------------------------------
# Words
# --------------------------------------------------------------------------

def card_kind(card: dict) -> str:
    target = card["target_word"].strip().lower()
    if _ARTICLE.match(target):
        return "noun"
    if card["native_word"].strip().lower().startswith("to "):
        return "verb"
    return "other"


def core_word(target_word: str) -> str:
    """The word itself: no article, no `sich`, no bracketed notes, no plural."""
    word = re.sub(r"\(.*?\)", " ", target_word).split(",")[0].strip().lower()
    word = _ARTICLE.sub("", word)
    word = re.sub(r"^sich\s+", "", word)
    parts = word.split()
    return max(parts, key=len) if parts else ""


def word_in_text(target_word: str, text: str) -> bool:
    """Loose check that a sentence uses the word in some inflected form.

    Only used for a soft warning: German inflection (umlauts, separable verbs)
    is too irregular for a hard rule.
    """
    core = core_word(target_word)
    if len(core) < 3:
        return True
    stems = {core[:4]}  # short on purpose: ablaut (bestehen / bestanden) changes the middle
    for prefix in _SEPARABLE:
        if core.startswith(prefix) and len(core) - len(prefix) >= 4:
            rest = core[len(prefix):][:4]
            # finite form (stellt ... heraus), participle (herausgestellt), zu-infinitive (herauszustellen)
            stems |= {rest, prefix + "ge" + rest, prefix + "zu" + rest}
    tokens = re.findall(r"\w+", text.lower())
    return any(tok.startswith(stem) for tok in tokens for stem in stems)


def word_stats(data: dict, card_id: str) -> dict:
    """How often a card was practised by voice: sessions, sentences, last date."""
    sessions = sentences = accepted = 0
    last = None
    for session in data.get("sessions", []):
        for word in session.get("words", []):
            if word["card_id"] != card_id or not word["sentences"]:
                continue
            sessions += 1
            sentences += len(word["sentences"])
            accepted += sum(1 for s in word["sentences"] if s["status"] == "accepted")
            if last is None or session["date"] > last:
                last = session["date"]
    return {"sessions": sessions, "sentences": sentences, "accepted": accepted, "last_practiced": last}


def priority(card: dict, stat: dict, today: date) -> float:
    """Higher = the word needs voice practice more.

    3 per lapse (rated again/hard), +2 / +1 for low FSRS stability, +4 for a
    word never practised by voice and -1 per earlier voice session (up to 3).
    Words practised in the last few days are handled by `rank_cards`.
    """
    score = 3 * card.get("lapses", 0)
    stability = card.get("stability") or 0
    if stability < 7:
        score += 2
    elif stability < 21:
        score += 1
    if stat["sessions"] == 0:
        score += 4
    score -= min(stat["sessions"], 3)
    return score


def practised_recently(stat: dict, today: date) -> bool:
    last = stat["last_practiced"]
    return bool(last) and (today - date.fromisoformat(last)).days <= RECENT_DAYS


def rank_cards(cards: list[dict], data: dict, today: date, rng: random.Random, exclude: set[str]) -> list[dict]:
    """Reviewed, visible cards that need voice practice most first (ties shuffled).

    Words practised in the last few days go to the end: they only come back when
    there are not enough other words.
    """
    usable = [
        c for c in cards
        if c.get("reps", 0) >= 1 and not c.get("suppressed") and c.get("target_word") and c["id"] not in exclude
    ]
    rows = []
    for c in usable:
        stat = word_stats(data, c["id"])
        rows.append((practised_recently(stat, today), -priority(c, stat, today), rng.random(), c))
    rows.sort(key=lambda row: row[:3])
    return [row[3] for row in rows]


def pick_words(ranked: list[dict], count: int) -> list[dict]:
    """Top `count` cards, but never more than ~60% of one kind (nouns / verbs).

    A mix is better for building templates: nouns fit after prepositions and
    articles, verbs carry the sentence. If the other kinds run out, the cap is lifted.
    """
    cap = max(1, round(count * 0.6))
    chosen: list[dict] = []
    kinds: dict[str, int] = {}
    for card in ranked:
        if len(chosen) == count:
            break
        kind = card_kind(card)
        if kinds.get(kind, 0) >= cap:
            continue
        chosen.append(card)
        kinds[kind] = kinds.get(kind, 0) + 1
    for card in ranked:  # not enough of the other kind: fill up
        if len(chosen) == count:
            break
        if card not in chosen:
            chosen.append(card)
    return chosen


def plan_entry(card: dict, data: dict) -> dict:
    return {
        "card_id": card["id"],
        "target_word": card["target_word"],
        "native_word": card["native_word"],
        "level": card.get("level"),
        "kind": card_kind(card),
        "practiced_times": word_stats(data, card["id"])["sessions"],
    }


def build_plan(cards: list[dict], data: dict, today: date, rng: random.Random, count: int = DEFAULT_COUNT) -> dict:
    ranked = rank_cards(cards, data, today, rng, set())
    chosen = pick_words(ranked, count)
    if not chosen:
        raise ValueError("There are no reviewed words to practise yet. Do a /nachhilfe-vocab session first.")
    return {
        "schema_version": 1,
        "session_id": "sp-" + uuid.UUID(int=rng.getrandbits(128)).hex[:8],
        "created": today.isoformat(),
        "words": [plan_entry(c, data) for c in chosen],
    }


def replacement(cards: list[dict], data: dict, plan: dict, card_id: str, today: date, rng: random.Random) -> dict:
    """The next-best word to put in the plan instead of `card_id`."""
    taken = {w["card_id"] for w in plan["words"]}
    ranked = rank_cards(cards, data, today, rng, taken)
    if not ranked:
        raise ValueError("No other word is available to swap in.")
    removed_kind = next((w["kind"] for w in plan["words"] if w["card_id"] == card_id), None)
    same_kind = [c for c in ranked if card_kind(c) == removed_kind]
    return plan_entry((same_kind or ranked)[0], data)


# --------------------------------------------------------------------------
# The prompt for the voice assistant
# --------------------------------------------------------------------------

def _report_example(plan: dict) -> str:
    first = plan["words"][0]
    example = {
        "session_id": plan["session_id"],
        "minutes_estimate": 20,
        "words": [
            {
                "card_id": first["card_id"],
                "word": first["target_word"],
                "sentences": [
                    {
                        "mine": "<my sentence, exactly as I said it>",
                        "status": "corrected",
                        "corrected": "<the corrected sentence>",
                        "frame": "<template with ___ for the changing parts>",
                        "errors": ["article"],
                        "repetitions": REPETITIONS,
                    }
                ],
                "recall": "ok",
            }
        ],
    }
    text = json.dumps(example, indent=2, ensure_ascii=False)
    return re.sub(r'\[\s+("[^"\]]*")\s+\]', r"[\1]", text)  # keep short lists on one line


def build_prompt(plan: dict, level: str) -> str:
    """The text the learner pastes into the voice assistant. Fixed wording, no model drift."""
    lines = [
        f"You are my German speaking coach. I am a {level} learner. Today's session ID: {plan['session_id']}.",
        "",
        f"GOAL: for each word below I build {SENTENCES_PER_WORD} sentences of my own, you fix them and add "
        f"{MODEL_SENTENCES} sentences of your own with the word, and I repeat all of them aloud until they feel "
        "automatic. I want to collect sentence patterns I can reuse in real conversations instead of building "
        "every sentence from scratch.",
        "",
        "WORDS (in this order; the ID in brackets is only for the final report):",
    ]
    for n, word in enumerate(plan["words"], start=1):
        lines.append(f"{n}. [{word['card_id']}] {word['target_word']} - {word['native_word']}")
    lines += [
        "",
        "FOR EACH WORD:",
        "1. Say the German word once, clearly, in German only. Then stay silent.",
        f"2. I make {SENTENCES_PER_WORD} sentences with it. Do NOT interrupt, correct or comment while I speak. "
        f"You wait until I say \"{FINISH_KEYWORD}\". If I say \"{HELP_KEYWORD}\", give me ONE simple sample "
        "sentence with the word, then stay silent again so I can build my own on it.",
        f"3. After \"{FINISH_KEYWORD}\": work through the sentences ONE AT A TIME, never two at once. For my first "
        "sentence: say it, then your corrected version in German (keep my idea and my words, change as little as "
        "possible), then one short explanation in German of what was wrong and why, then the English translation of the "
        "corrected sentence, once. Check the article, plural, \"sich\", preposition and case "
        "of the word as written above. If the word cannot be used correctly in my sentence or context, tell me and "
        "ask for a new sentence; never force it. Then STOP and drill this one sentence (step 4). Only after the drill "
        "is finished, go to my next sentence and do the same. When all my sentences are done, give me NEW sentence "
        f"number 1 of your own with the word (natural everyday German at my level, in a different situation from "
        "mine, then its English translation, once), drill it, and only then give me the next one. "
        f"You give {MODEL_SENTENCES} of them in total, so I learn to use the word in sentences I did not make myself.",
        f"4. Drill (for the ONE sentence you are on): I say it {REPETITIONS} times: slowly, at natural speed, then "
        "from memory without hearing you first. Listen, and tell me briefly, in German, if a sound or word was unclear (a hint "
        "only). Do not move on to the next sentence until I have done all repetitions of this one.",
        "",
        "AFTER THE LAST WORD - recall round: for each word, say the English translation of one of the sentences we "
        "drilled; I say the German sentence from memory. Tell me whether it was ok, hesitated or failed.",
        "",
        "LANGUAGE: speak ONLY German to me, in simple, clear B1 German at a slow-to-normal pace. All explanations, "
        "comments, hints and instructions are in German and short. English is allowed in exactly one place: the "
        "English translation of a sentence, said ONCE right after that sentence (once for each corrected sentence "
        "of mine and once for each of yours). The only other use is the English translation as the cue in the "
        "recall round. No other English, no explanations in English, no small talk.",
        "",
        f"WHEN I TYPE \"{REPORT_KEYWORD}\" in text chat after the practice: reply with ONLY one JSON code block, "
        "no other text, in exactly this format (one entry for EVERY sentence, in order: first the ones I made, "
        "including rejected and unusable ones, then your own):",
        _report_example(plan),
        "",
        f"RULES FOR THE JSON: status is one of {', '.join(STATUSES)}. "
        "accepted = my sentence was fine. corrected = you fixed it (\"corrected\" required). "
        "word_not_usable = the word did not fit my sentence (\"corrected\" empty). "
        "model_used = one of YOUR sentences that I repeated (\"mine\" empty, \"corrected\" = your sentence; "
        "give it errors [] and no frame needed). If a sentence of mine was unusable and you replaced it, that "
        "replacement is also model_used. errors: a list from this fixed set only: "
        f"{', '.join(ERROR_TYPES)}. repetitions: ALWAYS a whole number, how many times I really said the "
        "sentence (never null; use 3 if the count is unclear). "
        f"recall: ONE value per word, on the word entry itself, never on sentences: one of {', '.join(RECALL_RESULTS)} "
        "or null if there was no recall round. "
        "minutes_estimate: the total practice time; you have no clock, so estimate it from how much we did "
        "(I will correct it).",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# The pasted report
# --------------------------------------------------------------------------

def parse_report(text: str) -> tuple[dict | None, str | None]:
    """JSON from what the learner pasted: tolerates code fences and chatter around it."""
    text = text.strip()
    if not text:
        return None, "Nothing was pasted."
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None, "No JSON object found in what was pasted."
    try:
        report = json.loads(text[start : end + 1])
    except json.JSONDecodeError as err:
        return None, f"The pasted JSON is not valid: {err}"
    if not isinstance(report, dict):
        return None, "The pasted JSON must be an object."
    return report, None


def _text(value) -> str:
    return " ".join(str(value or "").split())


def validate_report(report: dict, plan: dict) -> tuple[dict | None, list[str], list[str]]:
    """Check a report against the planned session.

    Returns (clean report or None, errors that block the import, soft warnings).
    A planned word missing from the report just counts as not practised.
    """
    errors: list[str] = []
    warnings: list[str] = []

    if report.get("session_id") != plan["session_id"]:
        errors.append(
            f"session_id is {report.get('session_id')!r}, but the planned session is {plan['session_id']!r}. "
            "This report belongs to another session."
        )
    planned = {w["card_id"]: w for w in plan["words"]}

    minutes = report.get("minutes_estimate")
    if minutes is not None and (isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes <= 0):
        errors.append("minutes_estimate must be a positive number (or left out).")

    raw_words = report.get("words")
    if not isinstance(raw_words, list) or not raw_words:
        errors.append("'words' must be a non-empty list.")
        return None, errors, warnings

    words, seen = [], set()
    for wn, raw in enumerate(raw_words, start=1):
        if not isinstance(raw, dict):
            errors.append(f"Word {wn} must be an object.")
            continue
        card_id = raw.get("card_id")
        if card_id not in planned:
            errors.append(f"Word {wn}: card_id {card_id!r} is not one of this session's words.")
            continue
        if card_id in seen:
            errors.append(f"Word {wn}: {card_id} appears twice; put all its sentences in one entry.")
            continue
        seen.add(card_id)
        target = planned[card_id]["target_word"]

        raw_sentences = raw.get("sentences")
        if not isinstance(raw_sentences, list):
            errors.append(f"{target}: 'sentences' must be a list.")
            continue
        sentences = []
        sentence_recalls = []  # assistants sometimes put recall on sentences: use the worst as the word's
        for sn, s in enumerate(raw_sentences, start=1):
            label = f"{target}, sentence {sn}"
            if not isinstance(s, dict):
                errors.append(f"{label}: must be an object.")
                continue
            status = s.get("status")
            if status not in STATUSES:
                errors.append(f"{label}: status must be one of {', '.join(STATUSES)} (got {status!r}).")
                continue
            mine, corrected = _text(s.get("mine")), _text(s.get("corrected"))
            if status in NEEDS_CORRECTED and not corrected:
                errors.append(f"{label}: status {status} needs a 'corrected' sentence.")
                continue
            if status != "model_used" and not mine:
                errors.append(f"{label}: 'mine' is empty.")
                continue
            errs = s.get("errors") or []
            if not isinstance(errs, list) or any(e not in ERROR_TYPES for e in errs):
                errors.append(f"{label}: errors must be a list from: {', '.join(ERROR_TYPES)}.")
                continue
            reps = s.get("repetitions", 0)
            if isinstance(reps, bool) or not isinstance(reps, int) or not 0 <= reps <= 20:
                errors.append(f"{label}: repetitions must be a whole number from 0 to 20.")
                continue
            if s.get("recall") in RECALL_RESULTS:
                sentence_recalls.append(s["recall"])
            used = corrected or mine
            if status != "word_not_usable" and not word_in_text(target, used):
                warnings.append(f"{label}: the word '{target}' was not found in \"{used}\" (check it).")
            sentences.append(
                {
                    "mine": mine,
                    "status": status,
                    "corrected": corrected or None,
                    "frame": _text(s.get("frame")) or None,
                    "errors": list(dict.fromkeys(errs)),
                    "repetitions": reps,
                }
            )
        recall = raw.get("recall")
        if recall is None and sentence_recalls:
            recall = max(sentence_recalls, key=RECALL_RESULTS.index)  # failed > hesitated > ok
        if recall is not None and recall not in RECALL_RESULTS:
            errors.append(f"{target}: recall must be one of {', '.join(RECALL_RESULTS)} or null.")
            continue
        words.append(
            {
                "card_id": card_id,
                "target_word": target,
                "native_word": planned[card_id]["native_word"],
                "level": planned[card_id].get("level"),
                "sentences": sentences,
                "recall": recall,
            }
        )

    if errors:
        return None, errors, warnings
    missing = [w["target_word"] for cid, w in planned.items() if cid not in seen]
    if missing:
        warnings.append("Not in the report (counted as not practised): " + ", ".join(missing))
    clean = {
        "session_id": plan["session_id"],
        "minutes_estimate": minutes,
        "words": words,
        "not_practised": missing,
    }
    return clean, [], warnings


def session_summary(clean: dict) -> dict:
    """Numbers about one report, for the preview and the final message."""
    sentences = [s for w in clean["words"] for s in w["sentences"]]
    by_status = {st: sum(1 for s in sentences if s["status"] == st) for st in STATUSES}
    errors = [e for s in sentences for e in s["errors"]]
    return {
        "words_practised": sum(1 for w in clean["words"] if w["sentences"]),
        "sentences": len(sentences),
        "by_status": by_status,
        "repetitions": sum(s["repetitions"] for s in sentences),
        "errors": _ranked(errors),
        "frames": [s["frame"] for s in sentences if s["frame"]],
        "recall": {r: sum(1 for w in clean["words"] if w["recall"] == r) for r in RECALL_RESULTS},
    }


def _ranked(items: list[str], limit: int | None = None) -> list[list]:
    counts: dict[str, int] = {}
    for item in items:
        counts[item] = counts.get(item, 0) + 1
    rows = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [[k, v] for k, v in (rows[:limit] if limit else rows)]


# --------------------------------------------------------------------------
# For /nachhilfe-status
# --------------------------------------------------------------------------

def status_summary(data: dict, recent: int = 5) -> dict:
    """The Speaking section of the status report, from `speaking.json`."""
    sessions = data.get("sessions", [])
    sentences = [s for sess in sessions for w in sess["words"] for s in w["sentences"]]
    asked = [s for s in sentences if s["status"] != "model_used"]  # sentences I made myself
    accepted = sum(1 for s in asked if s["status"] == "accepted")
    return {
        "sessions": len(sessions),
        "minutes": sum(sess["minutes"] for sess in sessions),
        "words_practised": len({w["card_id"] for sess in sessions for w in sess["words"] if w["sentences"]}),
        "sentences": len(sentences),
        "own_sentences": len(asked),
        "accepted_share": round(100 * accepted / len(asked)) if asked else None,
        "top_errors": _ranked([e for s in sentences for e in s["errors"]], 5),
        "top_frames": [r for r in _ranked([s["frame"] for s in sentences if s["frame"]], 5) if r[1] > 1],
        "recent": [
            {
                "date": sess["date"],
                "minutes": sess["minutes"],
                "words": sum(1 for w in sess["words"] if w["sentences"]),
                "sentences": sum(len(w["sentences"]) for w in sess["words"]),
            }
            for sess in reversed(sessions[-recent:])
        ],
    }
