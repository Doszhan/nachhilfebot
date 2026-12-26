"""Single entrypoint for the nachhilfebot Python backend.

Usage: python3 -m nachhilfe <command> [args...]

Skills invoke this via the Bash tool and must never read/write the JSON
databases directly. Every command prints JSON (except `status`, which
prints a formatted plain-text report) so a skill never has to reconstruct
numbers itself.
"""
from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import uuid
from datetime import date, datetime
from pathlib import Path

from . import db, dialog, progress, retry, speaking, translate, vocab as vocab_cards
from .fsrs import Card, RATING_NAMES
from .fsrs import review as fsrs_review


def _is_inside_git_repo(path: Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=path,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return result.returncode == 0 and result.stdout.strip() == "true"
    except (OSError, subprocess.SubprocessError):
        return False


def _print(data) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def _is_due(card: dict, today: date) -> bool:
    """Due today (or never reviewed), and not hidden with `vocab-suppress`."""
    if card.get("suppressed"):
        return False
    return card["state"] == "new" or bool(card.get("due") and date.fromisoformat(card["due"]) <= today)


def cmd_init(args: argparse.Namespace) -> None:
    base_dir = Path.cwd()
    already_configured = (base_dir / "nachhilfe").exists()
    data_dir = db.set_data_root(base_dir)

    lang = args.target_language
    db.init_language(lang)

    hours_table = db.load_db("level-hours", lang)["transitions"]
    hours_needed = progress.hours_between(args.current_level, args.aim_level, hours_table)
    days_available = (date.fromisoformat(args.target_date) - date.today()).days
    minutes_per_day = progress.daily_minutes_target(hours_needed, days_available)

    profile = {
        "schema_version": db.SCHEMA_VERSION,
        "native_languages": [x.strip() for x in args.native.split(",") if x.strip()],
        "target_language": lang,
        "current_level": args.current_level,
        "aim_level": args.aim_level,
        "target_date": args.target_date,
        "created_at": date.today().isoformat(),
        "hours_needed_total": hours_needed,
        "daily_minutes_target": round(minutes_per_day),
    }
    db.save_db("profile", profile, lang)

    config = db.load_config()
    config["active_language"] = lang
    db.save_config(config)

    profile["data_dir"] = str(data_dir)
    profile["data_dir_already_configured"] = already_configured
    profile["data_dir_in_git_repo"] = _is_inside_git_repo(data_dir.parent)

    _print(profile)


def cmd_status(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    profile = db.load_db("profile", lang)
    status = db.load_db("status", lang)
    vocab = db.load_db("vocab", lang)
    grammar = db.load_db("grammar", lang)
    hours_table = db.load_db("level-hours", lang)["transitions"]
    thresholds = db.load_db("mastery-thresholds", lang)

    sessions = status["sessions"]
    today = date.today()

    hours_needed = progress.hours_between(profile["current_level"], profile["aim_level"], hours_table)
    done = progress.hours_done(sessions)

    report = {
        "profile": profile,
        "progress": {
            "hours_done": round(done, 2),
            "hours_needed": hours_needed,
            "hours_left": round(max(hours_needed - done, 0), 2),
            "bar": progress.progress_bar(done, hours_needed),
        },
        "progress_chart": progress.progress_chart(sessions, profile.get("created_at"), today),
        "streak": progress.compute_streak(sessions, today),
        "last_sessions": progress.last_n_sessions(sessions, 10),
        "active_days": progress.active_days_table(sessions, 10),
        "vocab_mastery": progress.mastery_breakdown(
            vocab["cards"], thresholds["very_good_stability_days"], thresholds["good_stability_days"]
        ),
        "vocab_due_forecast": progress.vocab_due_forecast(vocab["cards"], today),
        "mastery_thresholds": thresholds,
        "reading": {
            "average_last_5": progress.rolling_average(sessions, "reading", 5),
            "history": progress.score_history_table(sessions, "reading"),
        },
        "writing": {
            "average_last_5": progress.rolling_average(sessions, "writing", 5),
            "history": progress.score_history_table(sessions, "writing"),
        },
        "grammar": {
            "average_last_5": progress.rolling_average(sessions, "grammar", 5),
            "history": progress.score_history_table(sessions, "grammar"),
            "weak_topics": progress.weak_grammar_topics(grammar.get("mistake_counts", {})),
        },
        "translate": {
            "average_last_5": progress.rolling_average(sessions, "translate", 5),
            "history": progress.score_history_table(sessions, "translate"),
        },
        "dialog": {
            "average_last_5": progress.rolling_average(sessions, "dialog", 5),
            "history": progress.score_history_table(sessions, "dialog"),
        },
        "speaking": speaking.status_summary(db.load_optional(SPEAKING_DB, _SPEAKING_DEFAULT, lang)),
    }
    _print(report)


def cmd_session_start_banner(args: argparse.Namespace) -> None:
    config = db.load_config()
    lang = config.get("active_language")
    if not lang:
        print("[nachhilfebot] No learner profile yet. Run /nachhilfe-init to get started.")
        return

    profile = db.load_db("profile", lang)
    status = db.load_db("status", lang)
    vocab = db.load_db("vocab", lang)
    today = date.today()

    streak = progress.compute_streak(status["sessions"], today)
    due = sum(1 for c in vocab["cards"] if _is_due(c, today))

    lines = [
        f"[nachhilfebot] Learning: {profile['target_language']} "
        f"({profile['current_level']} -> {profile['aim_level']})",
        f"Streak: {streak['current']} day(s)",
    ]
    if due:
        lines.append(f"{due} vocab card(s) due today - run /nachhilfe-vocab!")
    print("\n".join(lines))


def cmd_paths(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    lang_dir = db.lang_dir(lang)
    _print(
        {
            "lang_dir": str(lang_dir),
            "custom_prompts": str(lang_dir / "CUSTOM_PROMPTS.md"),
        }
    )


def cmd_vocab_words(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    vocab = db.load_db("vocab", lang)
    _print(sorted({c["native_word"] for c in vocab["cards"]}))


def _find_card(vocab: dict, card_id: str) -> dict:
    for c in vocab["cards"]:
        if c["id"] == card_id:
            return c
    raise SystemExit(f"No such card id: {card_id}")


def cmd_vocab_reveal(args: argparse.Namespace) -> None:
    """Answer side of a card, shown only after the learner has answered.

    Also returns the stored example sentences (empty until `vocab-examples`
    saved some) and the learner's earlier decisions about synonyms.
    """
    lang = args.lang or db.active_language()
    c = _find_card(db.load_db("vocab", lang), args.card_id)
    synonyms = vocab_cards.synonym_lists(c)
    _print(
        {
            "id": c["id"],
            "native_word": c["native_word"],
            "target_word": c["target_word"],
            "examples": c.get("examples", []),
            "accepted_synonyms": synonyms["accepted"],
            "rejected_synonyms": synonyms["rejected"],
        }
    )


def cmd_vocab_examples(args: argparse.Namespace) -> None:
    """Store three example sentences (JSON on stdin) with their translations."""
    lang = args.lang or db.active_language()
    vocab = db.load_db("vocab", lang)
    c = _find_card(vocab, args.card_id)
    if c.get("examples") and not args.replace:
        raise SystemExit("This card already has examples; pass --replace to overwrite them.")
    try:
        raw = json.loads(sys.stdin.read())
    except json.JSONDecodeError as err:
        raise SystemExit(f"Examples must be valid JSON: {err}")
    examples, problem = vocab_cards.check_examples(raw)
    if problem:
        raise SystemExit(problem)
    c["examples"] = examples
    db.save_db("vocab", vocab, lang)
    _print({"id": c["id"], "target_word": c["target_word"], "examples": examples})


def cmd_vocab_synonym(args: argparse.Namespace) -> None:
    """Remember whether the learner wants a synonym counted as correct for this card."""
    lang = args.lang or db.active_language()
    vocab = db.load_db("vocab", lang)
    c = _find_card(vocab, args.card_id)
    word = " ".join(args.word.split())
    if not word:
        raise SystemExit("--word must not be empty.")
    lists = vocab_cards.record_synonym(c, word, args.verdict == "accept")
    db.save_db("vocab", vocab, lang)
    _print({"id": c["id"], "target_word": c["target_word"], "synonyms": lists})


def cmd_vocab_recent(args: argparse.Namespace) -> None:
    """The latest reviewed or added cards, for picking one to edit."""
    lang = args.lang or db.active_language()
    vocab = db.load_db("vocab", lang)
    _print(
        [
            {
                "id": c["id"],
                "native_word": c["native_word"],
                "target_word": c["target_word"],
                "level": c.get("level"),
                "last_review": c.get("last_review"),
            }
            for c in vocab_cards.recent_cards(vocab["cards"], args.limit)
        ]
    )


def cmd_vocab_edit_native(args: argparse.Namespace) -> None:
    """Change the native-language side of a card; the schedule is left alone."""
    lang = args.lang or db.active_language()
    vocab = db.load_db("vocab", lang)
    c = _find_card(vocab, args.card_id)
    new_word = " ".join(args.native_word.split())
    if not new_word:
        raise SystemExit("--native-word must not be empty.")
    old_word = c["native_word"]
    if new_word == old_word:
        raise SystemExit("That is already the card's native word; nothing to change.")
    clash = vocab_cards.duplicate_native(vocab["cards"], new_word, c["id"])
    if clash:
        raise SystemExit(
            f'Card {clash["id"]} ("{clash["target_word"]}") already uses the native word "{clash["native_word"]}".'
        )
    c["native_word"] = new_word
    db.save_db("vocab", vocab, lang)
    _print({"id": c["id"], "target_word": c["target_word"], "previous_native_word": old_word, "native_word": new_word})


def cmd_vocab_due(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    vocab = db.load_db("vocab", lang)
    today = date.today()
    due = [c for c in vocab["cards"] if _is_due(c, today)]
    due.sort(key=lambda c: (c["state"] != "new", c.get("due") or ""))
    _print([{"id": c["id"], "native_word": c["native_word"], "level": c.get("level")} for c in due[: args.limit]])


def cmd_vocab_add(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    vocab = db.load_db("vocab", lang)
    card = {
        "id": str(uuid.uuid4())[:8],
        "native_word": args.native_word,
        "target_word": args.target_word,
        "level": args.level,
        "state": "new",
        "difficulty": None,
        "stability": None,
        "reps": 0,
        "lapses": 0,
        "last_review": None,
        "due": None,
        "created_at": date.today().isoformat(),
    }
    vocab["cards"].append(card)
    db.save_db("vocab", vocab, lang)
    _print(card)


def cmd_vocab_review(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    vocab = db.load_db("vocab", lang)
    today = date.today()

    for c in vocab["cards"]:
        if c["id"] != args.card_id:
            continue
        card = Card(
            difficulty=c["difficulty"],
            stability=c["stability"],
            reps=c["reps"],
            lapses=c["lapses"],
            last_review=date.fromisoformat(c["last_review"]) if c["last_review"] else None,
            due=date.fromisoformat(c["due"]) if c["due"] else None,
            state=c["state"],
        )
        was_learned = card.state != "new"
        fsrs_review(card, RATING_NAMES[args.rating], today)
        if args.rating == "hard" and was_learned:
            # Same rule as `again` (a first look is never a lapse). Scheduling is
            # untouched: fsrs.py never reads `lapses`; the counter just also
            # records "right, but with a real error", so such words show up as weak.
            card.lapses += 1
        c.update(
            {
                "difficulty": round(card.difficulty, 4),
                "stability": round(card.stability, 4),
                "reps": card.reps,
                "lapses": card.lapses,
                "last_review": card.last_review.isoformat(),
                "last_reviewed_at": datetime.now().isoformat(),
                "due": card.due.isoformat(),
                "state": card.state,
            }
        )
        db.save_db("vocab", vocab, lang)

        if args.rating in retry.RETRY_RATINGS:
            state = db.load_optional(retry.STATE_NAME, retry.empty_state(today), lang)
            state = retry.record_failure(state, c["id"], args.rating, today)
            db.save_db(retry.STATE_NAME, state, lang)

        _print(c)
        return
    raise SystemExit(f"No such card id: {args.card_id}")


def cmd_vocab_retry_list(args: argparse.Namespace) -> None:
    """Cards rated again/hard in today's session that still need a retry.

    Only the native-language side is returned, like `vocab-due`.
    """
    lang = args.lang or db.active_language()
    vocab = db.load_db("vocab", lang)
    today = date.today()
    state = db.load_optional(retry.STATE_NAME, retry.empty_state(today), lang)
    by_id = {c["id"]: c for c in vocab["cards"]}
    pending = [
        {
            "id": row["id"],
            "native_word": by_id[row["id"]]["native_word"],
            "level": by_id[row["id"]].get("level"),
            "rating": row["rating"],
            "attempts": row["attempts"],
        }
        for row in retry.pending(state, today, args.max_attempts)
        if row["id"] in by_id
    ]
    _print({**retry.counts(state, today), "pending": pending})


def cmd_vocab_retry_record(args: argparse.Namespace) -> None:
    """Record the outcome of one retry question. Never touches FSRS state."""
    lang = args.lang or db.active_language()
    today = date.today()
    state = db.load_optional(retry.STATE_NAME, retry.empty_state(today), lang)
    try:
        state = retry.record_attempt(state, args.card_id, args.result == "correct", today)
    except KeyError:
        raise SystemExit(f"Card {args.card_id} is not in today's retry list.")
    db.save_db(retry.STATE_NAME, state, lang)
    entry = state["failed"][args.card_id]
    _print(
        {
            "card_id": args.card_id,
            "attempts": entry["attempts"],
            "fixed": entry["fixed"],
            "remaining": len(retry.pending(state, today, args.max_attempts)),
        }
    )


def cmd_vocab_suppress(args: argparse.Namespace) -> None:
    """Hide a flawed or duplicate card from review and translate practice."""
    lang = args.lang or db.active_language()
    vocab = db.load_db("vocab", lang)
    for c in vocab["cards"]:
        if c["id"] == args.card_id:
            if args.undo:
                c.pop("suppressed", None)
            else:
                c["suppressed"] = True
            db.save_db("vocab", vocab, lang)
            _print(c)
            return
    raise SystemExit(f"No such card id: {args.card_id}")


def _append_session(
    lang: str,
    session_type: str,
    minutes: int,
    score: float | None,
    topic: str | None,
    mistakes: list[str],
    session_date: str | None = None,
) -> dict:
    """Append to the session log and fold grammar mistake tags into the counts."""
    status = db.load_db("status", lang)
    session = {
        "id": str(uuid.uuid4())[:8],
        "date": session_date or date.today().isoformat(),
        "logged_at": datetime.now().isoformat(timespec="seconds"),
        "type": session_type,
        "minutes": minutes,
        "score": score,
        "topic": topic,
        "mistakes": mistakes,
    }
    status["sessions"].append(session)
    db.save_db("status", status, lang)

    if mistakes:
        grammar = db.load_db("grammar", lang)
        counts = grammar.setdefault("mistake_counts", {})
        for tag in mistakes:
            counts[tag] = counts.get(tag, 0) + 1
        db.save_db("grammar", grammar, lang)
    return session


def cmd_session_log(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    score = args.score
    if args.item_score:
        if score is not None:
            raise SystemExit("Pass either --score or --item-score, not both.")
        if not all(translate.valid_score(v) for v in args.item_score):
            raise SystemExit("Every --item-score must be between 0 and 10, in steps of 0.5.")
        score = progress.mean_score(args.item_score)
    session = _append_session(
        lang, args.type, args.minutes, score, args.topic, args.mistake or [], args.date
    )
    if args.type == "vocab":
        db.delete_db(retry.STATE_NAME, lang)  # the retry list belongs to this session
    _print(session)


def cmd_grammar_topics(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    grammar = db.load_db("grammar", lang)
    profile = db.load_db("profile", lang)
    level = args.level or profile["current_level"]
    _print(grammar.get("topics", {}).get(level, []))


def cmd_grammar_weak(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    grammar = db.load_db("grammar", lang)
    _print(progress.weak_grammar_topics(grammar.get("mistake_counts", {}), args.limit))


# ---------------------------------------------------------------- translate

TRANSLATE_DB = "translate"
TRANSLATE_SESSION = "translate-session"
_TRANSLATE_DEFAULT = {"schema_version": 1, "settings": {}, "cards": {}}


def _translate_state(lang: str) -> dict:
    return db.load_optional(TRANSLATE_DB, _TRANSLATE_DEFAULT, lang)


def _open_translate_session(lang: str) -> dict:
    session = db.load_optional(TRANSLATE_SESSION, {}, lang)
    if not session:
        raise SystemExit("No translate session is open. Run translate-start first.")
    return session


def _all_grammar_topics(grammar: dict) -> set[str]:
    return {t for topics in grammar.get("topics", {}).values() for t in topics}


def _read_stdin_or(value: str | None, what: str) -> str:
    text = value if value is not None else sys.stdin.read()
    if not text.strip():
        raise SystemExit(f"Empty {what}.")
    return text


def cmd_translate_config(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    profile = db.load_db("profile", lang)
    state = _translate_state(lang)
    if args.source_language:
        state["settings"]["source_language"] = args.source_language
        db.save_db(TRANSLATE_DB, state, lang)
    _print(
        {
            "source_language": state["settings"].get("source_language"),
            "default_source_language": profile["native_languages"][0],
            "native_languages": profile["native_languages"],
        }
    )


def cmd_translate_start(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    today = date.today()

    existing = db.load_optional(TRANSLATE_SESSION, {}, lang)
    if existing and existing.get("date") == today.isoformat() and not (args.new or args.preview):
        _print(
            {
                "resumed": True,
                "source_language": existing["source_language"],
                "level": existing["level"],
                "slots": existing["slots"],
                "sentences_submitted": bool(existing.get("sentences")),
                "recorded": sorted(int(n) for n in existing.get("results", {})),
            }
        )
        return

    profile = db.load_db("profile", lang)
    vocab = db.load_db("vocab", lang)
    grammar = db.load_db("grammar", lang)
    state = _translate_state(lang)
    level = profile["current_level"]
    source_language = (
        args.source_language
        or state["settings"].get("source_language")
        or profile["native_languages"][0]
    )
    try:
        slots = translate.build_slots(
            vocab["cards"],
            state["cards"],
            grammar.get("mistake_counts", {}),
            grammar.get("topics", {}).get(level, []),
            lang,
            today,
            count=args.count,
            per_sentence=args.per_sentence,
            seed=args.seed,
        )
    except ValueError as err:
        raise SystemExit(str(err))

    session = {
        "schema_version": 1,
        "date": today.isoformat(),
        "source_language": source_language,
        "level": level,
        "slots": slots,
        "sentences": {},
        "answers": {},
        "checks": {},
        "results": {},
    }
    if not args.preview:
        db.save_db(TRANSLATE_SESSION, session, lang)
    _print(
        {
            "resumed": False,
            "preview": args.preview,
            "source_language": source_language,
            "level": level,
            "slots": slots,
        }
    )


def cmd_translate_submit(args: argparse.Namespace) -> None:
    """The model hands in the sentences it wrote (JSON on stdin); code validates them."""
    lang = args.lang or db.active_language()
    session = _open_translate_session(lang)
    if session.get("answers"):
        raise SystemExit("Answers were already collected; sentences can no longer be replaced.")
    try:
        submitted = json.loads(_read_stdin_or(args.json, "submission"))
    except json.JSONDecodeError as err:
        raise SystemExit(f"Submission is not valid JSON: {err}")

    errors = translate.validate_submission(session["slots"], submitted, lang)
    if errors:
        raise SystemExit("Sentences rejected - fix and resubmit all of them:\n- " + "\n- ".join(errors))

    session["sentences"] = {
        str(item["n"]): {
            "source": item["source"].strip(),
            "reference": item["reference"].strip(),
            "keys": [
                {"card_id": k["card_id"], "tokens": translate.key_tokens(k)} for k in item["keys"]
            ],
        }
        for item in submitted
    }
    db.save_db(TRANSLATE_SESSION, session, lang)
    _print({"accepted": len(session["sentences"])})


def cmd_translate_next(args: argparse.Namespace) -> None:
    """The next sentence to show the learner: only the source text, never the reference."""
    lang = args.lang or db.active_language()
    session = _open_translate_session(lang)
    if not session.get("sentences"):
        raise SystemExit("No sentences submitted yet. Run translate-submit first.")
    total = len(session["slots"])
    answered = len(session["results"])
    for slot in session["slots"]:
        n = str(slot["n"])
        if n not in session["results"]:
            _print(
                {
                    "done": False,
                    "n": slot["n"],
                    "total": total,
                    "answered": answered,
                    "source": session["sentences"][n]["source"],
                    "already_checked": n in session["checks"],
                }
            )
            return
    _print({"done": True, "total": total, "answered": answered})


def cmd_translate_check(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    session = _open_translate_session(lang)
    n = str(args.n)
    if n not in session.get("sentences", {}):
        raise SystemExit(f"No sentence {n} in this session.")
    if n in session["results"]:
        raise SystemExit(f"Sentence {n} already has a grade.")
    answer = _read_stdin_or(args.answer, "answer").strip()

    slot = next(s for s in session["slots"] if str(s["n"]) == n)
    sentence = session["sentences"][n]
    result = translate.check_answer(answer, sentence, slot["grammar_topic"], lang)
    session["answers"][n] = answer
    session["checks"][n] = result
    if result["exact_match"]:
        session["results"][n] = {"score": 10.0, "mistakes": [], "accepted": [], "auto": True}
    db.save_db(TRANSLATE_SESSION, session, lang)
    _print(
        {
            "n": args.n,
            "reference": sentence["reference"],
            "grammar_topic": slot["grammar_topic"],
            **result,
            "score_recorded": result["exact_match"],
            "score": 10.0 if result["exact_match"] else None,
        }
    )


def cmd_translate_record(args: argparse.Namespace) -> None:
    """Store the model's 0-10 grade for one sentence, within the code's guard rails."""
    lang = args.lang or db.active_language()
    session = _open_translate_session(lang)
    n = str(args.n)
    if n not in session["checks"]:
        raise SystemExit(f"Run translate-check for sentence {n} first.")
    if n in session["results"]:
        raise SystemExit(f"Sentence {n} already has a grade.")

    grammar = db.load_db("grammar", lang)
    known = _all_grammar_topics(grammar)
    mistakes = args.mistake or []
    unknown = [m for m in mistakes if m not in known]
    if unknown:
        raise SystemExit(
            f"Unknown grammar topic tag(s): {unknown}. Use the exact strings from grammar-topics."
        )

    slot = next(s for s in session["slots"] if str(s["n"]) == n)
    slot_ids = {c["id"] for c in slot["cards"]}
    accepted = set(args.accept or [])
    if not accepted <= slot_ids:
        raise SystemExit(f"--accept ids must be target cards of sentence {n}: {sorted(slot_ids)}")

    if not translate.valid_score(args.score):
        raise SystemExit("--score must be between 0 and 10, in steps of 0.5.")
    ceiling, reason = translate.score_ceiling(session["checks"][n]["keys"], accepted, mistakes)
    if args.score > ceiling:
        raise SystemExit(
            f"A score above {ceiling:g} is not allowed: {reason}. Lower the score, or pass "
            "--accept <card_id> if the learner used an equally valid expression for a target word."
        )

    session["results"][n] = {
        "score": args.score,
        "mistakes": mistakes,
        "accepted": sorted(accepted),
        "auto": False,
    }
    db.save_db(TRANSLATE_SESSION, session, lang)
    _print({"n": args.n, "score": args.score, "answered": len(session["results"])})


def cmd_translate_finish(args: argparse.Namespace) -> None:
    """Score the session, update per-word stats, log it, and close it."""
    lang = args.lang or db.active_language()
    today = date.today()
    session = _open_translate_session(lang)
    results = session["results"]
    open_ns = [s["n"] for s in session["slots"] if str(s["n"]) not in results]
    if open_ns and not args.allow_partial:
        raise SystemExit(
            f"Sentences without a grade: {open_ns}. Finish them, or pass --allow-partial."
        )
    if not results:
        raise SystemExit("Nothing was answered; nothing to log.")

    answered = [s for s in session["slots"] if str(s["n"]) in results]
    scores = {s["n"]: translate.result_score(results[str(s["n"])]) for s in answered}
    score = progress.mean_score(list(scores.values()))

    vocab = db.load_db("vocab", lang)
    by_id = {c["id"]: c for c in vocab["cards"]}
    state = _translate_state(lang)
    hit, missed, spelling = [], [], []
    marker_missing: list[str] = []
    mistakes: list[str] = []
    for slot in answered:
        n = str(slot["n"])
        result = results[n]
        check = session["checks"][n]
        mistakes.extend(result["mistakes"])
        if check["grammar_marker_found"] is False and slot["grammar_topic"]:
            marker_missing.append(slot["grammar_topic"])
        for key in check["keys"]:
            outcome = translate.card_outcome(key, set(result["accepted"]))
            translate.update_stats(state["cards"], key["card_id"], outcome, today)
            entry = {"id": key["card_id"], "target_word": by_id[key["card_id"]]["target_word"], "n": slot["n"]}
            {"hit": hit, "spelling": spelling, "miss": missed}[outcome].append(entry)
    db.save_db(TRANSLATE_DB, state, lang)

    logged = _append_session(
        lang,
        "translate",
        args.minutes,
        score,
        f"Translation ({session['source_language']} -> {lang})",
        mistakes,
    )
    db.delete_db(TRANSLATE_SESSION, lang)
    _print(
        {
            "session": logged,
            "score": score,
            "answered": len(answered),
            "total": len(session["slots"]),
            "sentence_scores": [{"n": n, "score": sc} for n, sc in scores.items()],
            "perfect": sum(1 for sc in scores.values() if sc == 10),
            "vocab_missed": missed,
            "vocab_spelling": spelling,
            "vocab_hit": hit,
            "grammar_mistakes": [[t, mistakes.count(t)] for t in sorted(set(mistakes), key=lambda t: (-mistakes.count(t), t))],
            "construction_possibly_avoided": sorted(set(marker_missing)),
        }
    )


# ------------------------------------------------------------------- dialog

DIALOG_DB = "dialog"
DIALOG_SESSION = "dialog-session"
_DIALOG_DEFAULT = {"schema_version": 1, "recent": []}


def _open_dialog_session(lang: str) -> dict:
    session = db.load_optional(DIALOG_SESSION, {}, lang)
    if not session:
        raise SystemExit("No dialog is open. Run dialog-start first.")
    return session


def _dialog_view(session: dict, resumed: bool) -> dict:
    return {
        "resumed": resumed,
        "level": session["level"],
        "domain": session["domain"],
        "request": session["request"],
        "recent_titles": session["recent_titles"],
        "turns": session["turns"],
        "surprise_after_turn": session["surprise_after_turn"],
        "scenario": session["scenario"],
        "answered": len(session["results"]),
    }


def cmd_dialog_start(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    today = date.today()

    existing = db.load_optional(DIALOG_SESSION, {}, lang)
    if existing and existing.get("date") == today.isoformat() and not (args.new or args.request):
        _print(_dialog_view(existing, resumed=True))
        return

    profile = db.load_db("profile", lang)
    history = db.load_optional(DIALOG_DB, _DIALOG_DEFAULT, lang)
    session = dialog.build_session(
        profile["current_level"],
        history.get("recent", []),
        random.Random(args.seed),
        turns=args.turns,
        request=args.request,
    )
    session.update({"schema_version": 1, "date": today.isoformat()})
    db.save_db(DIALOG_SESSION, session, lang)
    _print(_dialog_view(session, resumed=False))


def cmd_dialog_setup(args: argparse.Namespace) -> None:
    """The model registers the situation it invented, before the first answer is graded."""
    lang = args.lang or db.active_language()
    session = _open_dialog_session(lang)
    if session["results"]:
        raise SystemExit("The dialog has already begun; its situation can no longer change.")
    title = args.title.strip()
    if not title:
        raise SystemExit("--title must not be empty.")
    repeated = next(
        (t for t in session["recent_titles"] if t.strip().lower() == title.lower()), None
    )
    if repeated:
        raise SystemExit(f"'{repeated}' was played recently. Invent a different situation.")
    session["scenario"] = {"title": title}
    db.save_db(DIALOG_SESSION, session, lang)
    _print({"scenario": session["scenario"], "turns": session["turns"]})


def cmd_dialog_record(args: argparse.Namespace) -> None:
    """Grade one learner answer from three sub-scores; the code adds them up."""
    lang = args.lang or db.active_language()
    session = _open_dialog_session(lang)
    if not session["scenario"]:
        raise SystemExit("Register the situation first: run dialog-setup --title \"...\".")
    if len(session["results"]) >= session["turns"]:
        raise SystemExit("All answers of this dialog are graded. Run dialog-finish.")
    problem = dialog.check_subscores(args.fit, args.accuracy, args.natural)
    if problem:
        raise SystemExit(problem)

    known = _all_grammar_topics(db.load_db("grammar", lang))
    mistakes = args.mistake or []
    unknown = [m for m in mistakes if m not in known]
    if unknown:
        raise SystemExit(
            f"Unknown grammar topic tag(s): {unknown}. Use the exact strings from grammar-topics."
        )

    score = dialog.turn_score(args.fit, args.accuracy, args.natural)
    session["results"].append(
        {
            "n": len(session["results"]) + 1,
            "fit": args.fit,
            "accuracy": args.accuracy,
            "natural": args.natural,
            "score": score,
            "mistakes": mistakes,
        }
    )
    db.save_db(DIALOG_SESSION, session, lang)
    answered = len(session["results"])
    _print(
        {
            "n": answered,
            "score": score,
            "answered": answered,
            "remaining": session["turns"] - answered,
            "surprise_due": answered == session["surprise_after_turn"],
        }
    )


def cmd_dialog_finish(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    session = _open_dialog_session(lang)
    results = session["results"]
    if not results:
        raise SystemExit("Nothing was answered; nothing to log.")
    if len(results) < session["turns"] and not args.allow_partial:
        raise SystemExit(
            f"Only {len(results)} of {session['turns']} answers are graded. "
            "Finish the dialog, or pass --allow-partial."
        )

    scores = [r["score"] for r in results]
    score = progress.mean_score(scores)
    mistakes = [m for r in results for m in r["mistakes"]]
    scenario = session["scenario"]
    logged = _append_session(lang, "dialog", args.minutes, score, scenario["title"], mistakes)

    history = db.load_optional(DIALOG_DB, _DIALOG_DEFAULT, lang)
    history.setdefault("recent", []).append(scenario["title"])
    history["recent"] = history["recent"][-dialog.RECENT_MEMORY :]
    db.save_db(DIALOG_DB, history, lang)
    db.delete_db(DIALOG_SESSION, lang)

    _print(
        {
            "session": logged,
            "score": score,
            "answered": len(results),
            "turns": session["turns"],
            "turn_scores": [
                {k: r[k] for k in ("n", "score", "fit", "accuracy", "natural")} for r in results
            ],
            "weakest_turn": min(results, key=lambda r: (r["score"], r["n"]))["n"],
            "grammar_mistakes": [
                [t, mistakes.count(t)] for t in sorted(set(mistakes), key=lambda t: (-mistakes.count(t), t))
            ],
            "surprise_planned": session["surprise_after_turn"] is not None,
        }
    )


# ----------------------------------------------------------------- speaking

SPEAKING_DB = "speaking"
SPEAKING_PLAN = "speaking-plan"
_SPEAKING_DEFAULT = {"schema_version": 1, "sessions": []}


def _speaking_view(lang: str, plan: dict, resumed: bool) -> dict:
    profile = db.load_db("profile", lang)
    return {
        "resumed": resumed,
        "session_id": plan["session_id"],
        "created": plan["created"],
        "level": profile["current_level"],
        "words": plan["words"],
        "finish_keyword": speaking.FINISH_KEYWORD,
        "help_keyword": speaking.HELP_KEYWORD,
        "report_keyword": speaking.REPORT_KEYWORD,
        "prompt": speaking.build_prompt(plan, profile["current_level"]),
    }


def _open_speaking_plan(lang: str) -> dict:
    plan = db.load_optional(SPEAKING_PLAN, {}, lang)
    if not plan:
        raise SystemExit("No speaking session is planned. Run speaking-plan first.")
    return plan


def cmd_speaking_plan(args: argparse.Namespace) -> None:
    """Pick the words for one voice-practice session and build the prompt for the assistant."""
    lang = args.lang or db.active_language()
    existing = db.load_optional(SPEAKING_PLAN, {}, lang)
    if existing and not args.new:
        _print(_speaking_view(lang, existing, resumed=True))
        return
    vocab = db.load_db("vocab", lang)
    data = db.load_optional(SPEAKING_DB, _SPEAKING_DEFAULT, lang)
    try:
        plan = speaking.build_plan(vocab["cards"], data, date.today(), random.Random(args.seed), args.count)
    except ValueError as err:
        raise SystemExit(str(err))
    db.save_db(SPEAKING_PLAN, plan, lang)
    _print(_speaking_view(lang, plan, resumed=False))


def cmd_speaking_swap(args: argparse.Namespace) -> None:
    """Replace one planned word with the next-best one (or with `--to`)."""
    lang = args.lang or db.active_language()
    plan = _open_speaking_plan(lang)
    vocab = db.load_db("vocab", lang)
    data = db.load_optional(SPEAKING_DB, _SPEAKING_DEFAULT, lang)
    index = next((i for i, w in enumerate(plan["words"]) if w["card_id"] == args.card_id), None)
    if index is None:
        raise SystemExit(f"Card {args.card_id} is not in the planned session.")
    if args.to:
        card = _find_card(vocab, args.to)
        if any(w["card_id"] == card["id"] for w in plan["words"]):
            raise SystemExit(f"Card {card['id']} is already in the planned session.")
        entry = speaking.plan_entry(card, data)
    else:
        try:
            entry = speaking.replacement(
                vocab["cards"], data, plan, args.card_id, date.today(), random.Random(args.seed)
            )
        except ValueError as err:
            raise SystemExit(str(err))
    plan["words"][index] = entry
    db.save_db(SPEAKING_PLAN, plan, lang)
    _print(_speaking_view(lang, plan, resumed=True))


def cmd_speaking_import(args: argparse.Namespace) -> None:
    """Check (and, without --dry-run, save) the report pasted back from the assistant."""
    lang = args.lang or db.active_language()
    plan = _open_speaking_plan(lang)
    text = _read_stdin_or(args.json, "report")
    report, problem = speaking.parse_report(text)
    errors: list[str] = [problem] if problem else []
    warnings: list[str] = []
    clean = None
    if report is not None:
        clean, errors, warnings = speaking.validate_report(report, plan)

    minutes = args.minutes if args.minutes is not None else (clean or {}).get("minutes_estimate")
    if clean is not None and minutes is None:
        errors = [*errors, "No minutes: the report has no minutes_estimate. Pass --minutes <N>."]
    if minutes is not None and not 0 < minutes <= speaking.MAX_MINUTES:
        errors = [*errors, f"Minutes must be between 1 and {speaking.MAX_MINUTES}."]
    minutes = round(minutes) if minutes else None

    data = db.load_optional(SPEAKING_DB, _SPEAKING_DEFAULT, lang)
    if any(s["session_id"] == plan["session_id"] for s in data["sessions"]):
        errors = [*errors, f"Session {plan['session_id']} was already imported."]

    ok = clean is not None and not errors
    summary = speaking.session_summary(clean) if clean is not None else None
    if args.dry_run or not ok:
        if not args.dry_run:
            raise SystemExit("Not imported:\n- " + "\n- ".join(errors))
        _print({"ok": ok, "errors": errors, "warnings": warnings, "minutes": minutes, "summary": summary})
        return

    session_date = args.date or date.today().isoformat()
    data["sessions"].append(
        {
            "session_id": plan["session_id"],
            "date": session_date,
            "minutes": minutes,
            "words": clean["words"],
            "not_practised": clean["not_practised"],
        }
    )
    db.save_db(SPEAKING_DB, data, lang)
    logged = _append_session(lang, "speaking", minutes, None, "speaking-external", [], session_date)
    db.delete_db(SPEAKING_PLAN, lang)
    _print(
        {
            "ok": True,
            "session": logged,
            "warnings": warnings,
            "summary": summary,
            "totals": speaking.status_summary(data),
        }
    )


def cmd_config_get(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    _print(db.load_db(args.file, lang))


def cmd_config_set_hours(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    data = db.load_db("level-hours", lang)
    data["transitions"][args.transition] = args.hours
    db.save_db("level-hours", data, lang)
    _print(data)


def cmd_config_set_threshold(args: argparse.Namespace) -> None:
    lang = args.lang or db.active_language()
    data = db.load_db("mastery-thresholds", lang)
    data[args.key] = args.value
    db.save_db("mastery-thresholds", data, lang)
    _print(data)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nachhilfe")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create a learner profile and DB files")
    p.add_argument("--native", required=True, help="comma-separated native language(s)")
    p.add_argument("--target-language", required=True, help="e.g. de")
    p.add_argument("--current-level", required=True, choices=progress.LEVELS)
    p.add_argument("--aim-level", required=True, choices=progress.LEVELS)
    p.add_argument("--target-date", required=True, help="YYYY-MM-DD")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("status", help="full status report as JSON")
    p.add_argument("--lang")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("session-start-banner", help="one-line SessionStart hook banner")
    p.set_defaults(func=cmd_session_start_banner)

    p = sub.add_parser("paths", help="resolve the active language's data directory")
    p.add_argument("--lang")
    p.set_defaults(func=cmd_paths)

    p = sub.add_parser("vocab-words", help="existing native-language words, for duplicate avoidance")
    p.add_argument("--lang")
    p.set_defaults(func=cmd_vocab_words)

    p = sub.add_parser("vocab-reveal", help="reveal a card's correct answer, for grading")
    p.add_argument("--lang")
    p.add_argument("--card-id", required=True)
    p.set_defaults(func=cmd_vocab_reveal)

    p = sub.add_parser("vocab-examples", help="store three example sentences (JSON on stdin) for a card")
    p.add_argument("--lang")
    p.add_argument("--card-id", required=True)
    p.add_argument("--replace", action="store_true", help="overwrite existing examples")
    p.set_defaults(func=cmd_vocab_examples)

    p = sub.add_parser("vocab-synonym", help="remember whether a synonym counts as correct for a card")
    p.add_argument("--lang")
    p.add_argument("--card-id", required=True)
    p.add_argument("--word", required=True, help="the synonym the learner gave")
    p.add_argument("--verdict", required=True, choices=["accept", "reject"])
    p.set_defaults(func=cmd_vocab_synonym)

    p = sub.add_parser("vocab-recent", help="the latest reviewed or added cards, to pick one to edit")
    p.add_argument("--lang")
    p.add_argument("--limit", type=int, default=vocab_cards.RECENT_DEFAULT)
    p.set_defaults(func=cmd_vocab_recent)

    p = sub.add_parser("vocab-edit-native", help="change a card's native-language word (schedule untouched)")
    p.add_argument("--lang")
    p.add_argument("--card-id", required=True)
    p.add_argument("--native-word", required=True)
    p.set_defaults(func=cmd_vocab_edit_native)

    p = sub.add_parser("vocab-due", help="cards due for review")
    p.add_argument("--lang")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_vocab_due)

    p = sub.add_parser("vocab-add", help="add a new vocab card")
    p.add_argument("--lang")
    p.add_argument("--native-word", required=True)
    p.add_argument("--target-word", required=True)
    p.add_argument("--level", required=True, choices=progress.LEVELS)
    p.set_defaults(func=cmd_vocab_add)

    p = sub.add_parser("vocab-review", help="apply an FSRS rating to a card")
    p.add_argument("--lang")
    p.add_argument("--card-id", required=True)
    p.add_argument("--rating", required=True, choices=list(RATING_NAMES))
    p.set_defaults(func=cmd_vocab_review)

    p = sub.add_parser(
        "vocab-retry-list",
        help="cards rated again/hard in today's session that still need a retry (no FSRS)",
    )
    p.add_argument("--lang")
    p.add_argument("--max-attempts", type=int, default=retry.DEFAULT_MAX_ATTEMPTS)
    p.set_defaults(func=cmd_vocab_retry_list)

    p = sub.add_parser(
        "vocab-retry-record", help="record one retry answer; never changes FSRS state"
    )
    p.add_argument("--lang")
    p.add_argument("--card-id", required=True)
    p.add_argument("--result", required=True, choices=["correct", "wrong"])
    p.add_argument("--max-attempts", type=int, default=retry.DEFAULT_MAX_ATTEMPTS)
    p.set_defaults(func=cmd_vocab_retry_record)

    p = sub.add_parser(
        "vocab-suppress", help="hide a flawed/duplicate card from review and translate practice"
    )
    p.add_argument("--lang")
    p.add_argument("--card-id", required=True)
    p.add_argument("--undo", action="store_true", help="make the card active again")
    p.set_defaults(func=cmd_vocab_suppress)

    p = sub.add_parser("session-log", help="log a completed session")
    p.add_argument("--lang")
    p.add_argument(
        "--type", required=True,
        choices=["vocab", "writing", "reading", "grammar", "translate", "dialog", "speaking"],
    )
    p.add_argument("--minutes", type=int, required=True)
    p.add_argument("--score", type=float)
    p.add_argument(
        "--item-score",
        type=float,
        action="append",
        help="0-10 grade of one exercise; repeat per exercise, the plugin logs their average",
    )
    p.add_argument("--topic")
    p.add_argument(
        "--mistake",
        action="append",
        help="a grammar topic tag (exact string from grammar-topics); repeat for multiple",
    )
    p.add_argument("--date")
    p.set_defaults(func=cmd_session_log)

    p = sub.add_parser("grammar-topics", help="taxonomy for a level")
    p.add_argument("--lang")
    p.add_argument("--level", choices=progress.LEVELS)
    p.set_defaults(func=cmd_grammar_topics)

    p = sub.add_parser("grammar-weak", help="topics with the most tagged mistakes")
    p.add_argument("--lang")
    p.add_argument("--limit", type=int, default=5)
    p.set_defaults(func=cmd_grammar_weak)

    p = sub.add_parser("translate-config", help="show or set the translate source language")
    p.add_argument("--lang")
    p.add_argument("--source-language", help="language the sentences are written in, e.g. Russian")
    p.set_defaults(func=cmd_translate_config)

    p = sub.add_parser(
        "translate-start",
        help="plan a translate session: target words and grammar topics from your weak spots",
    )
    p.add_argument("--lang")
    p.add_argument("--count", type=int, default=translate.DEFAULT_COUNT)
    p.add_argument("--per-sentence", type=int, default=translate.DEFAULT_PER_SENTENCE)
    p.add_argument("--source-language")
    p.add_argument("--seed", type=int)
    p.add_argument("--preview", action="store_true", help="show the plan without opening a session")
    p.add_argument("--new", action="store_true", help="discard today's open session and start over")
    p.set_defaults(func=cmd_translate_start)

    p = sub.add_parser(
        "translate-submit", help="hand in the generated sentences (JSON on stdin) for validation"
    )
    p.add_argument("--lang")
    p.add_argument("--json", help="the JSON text; read from stdin when omitted")
    p.set_defaults(func=cmd_translate_submit)

    p = sub.add_parser("translate-next", help="the next source sentence to show the learner")
    p.add_argument("--lang")
    p.set_defaults(func=cmd_translate_next)

    p = sub.add_parser(
        "translate-check", help="compare the learner's answer (stdin) with the reference"
    )
    p.add_argument("--lang")
    p.add_argument("--n", type=int, required=True)
    p.add_argument("--answer", help="the answer text; read from stdin when omitted")
    p.set_defaults(func=cmd_translate_check)

    p = sub.add_parser("translate-record", help="store the 0-10 grade for one sentence")
    p.add_argument("--lang")
    p.add_argument("--n", type=int, required=True)
    p.add_argument("--score", type=float, required=True, help="0-10, in steps of 0.5 (see RUBRIC.md)")
    p.add_argument("--mistake", action="append", help="exact grammar-topic tag; repeat for several")
    p.add_argument(
        "--accept",
        action="append",
        help="card id whose word the learner replaced with an equally valid expression",
    )
    p.set_defaults(func=cmd_translate_record)

    p = sub.add_parser("translate-finish", help="score, update stats, log and close the session")
    p.add_argument("--lang")
    p.add_argument("--minutes", type=int, required=True)
    p.add_argument("--allow-partial", action="store_true")
    p.set_defaults(func=cmd_translate_finish)

    p = sub.add_parser(
        "dialog-start",
        help="open a real-life dialog: an area-of-life nudge, recent situations to avoid, a surprise plan",
    )
    p.add_argument("--lang")
    p.add_argument("--turns", type=int, default=dialog.DEFAULT_TURNS)
    p.add_argument("--request", help="a situation the learner asked for, e.g. 'at the pharmacy'")
    p.add_argument("--seed", type=int)
    p.add_argument("--new", action="store_true", help="discard today's open dialog and start over")
    p.set_defaults(func=cmd_dialog_start)

    p = sub.add_parser(
        "dialog-setup", help="register the situation you invented (a short English title)"
    )
    p.add_argument("--lang")
    p.add_argument("--title", required=True)
    p.set_defaults(func=cmd_dialog_setup)

    p = sub.add_parser("dialog-record", help="grade the learner's last answer (three sub-scores)")
    p.add_argument("--lang")
    p.add_argument("--fit", type=int, required=True, help=f"0-{dialog.FIT_MAX}: answers what was asked / fits the situation")
    p.add_argument("--accuracy", type=int, required=True, help=f"0-{dialog.ACCURACY_MAX}: grammar and word choice")
    p.add_argument("--natural", type=int, required=True, help=f"0-{dialog.NATURAL_MAX}: sounds like real speech, right register")
    p.add_argument("--mistake", action="append", help="exact grammar-topic tag; repeat for several")
    p.set_defaults(func=cmd_dialog_record)

    p = sub.add_parser("dialog-finish", help="average the answers, log the session and close the dialog")
    p.add_argument("--lang")
    p.add_argument("--minutes", type=int, required=True)
    p.add_argument("--allow-partial", action="store_true")
    p.set_defaults(func=cmd_dialog_finish)

    p = sub.add_parser(
        "speaking-plan",
        help="pick words for a voice session with an outside assistant and build its prompt",
    )
    p.add_argument("--lang")
    p.add_argument("--count", type=int, default=speaking.DEFAULT_COUNT)
    p.add_argument("--seed", type=int)
    p.add_argument("--new", action="store_true", help="discard the open plan and pick new words")
    p.set_defaults(func=cmd_speaking_plan)

    p = sub.add_parser("speaking-swap", help="replace one planned word with another")
    p.add_argument("--lang")
    p.add_argument("--card-id", required=True, help="the planned word to replace")
    p.add_argument("--to", help="card id of the word to use instead; default: the next-best word")
    p.add_argument("--seed", type=int)
    p.set_defaults(func=cmd_speaking_swap)

    p = sub.add_parser(
        "speaking-import",
        help="check and save the report pasted back from the assistant (JSON on stdin)",
    )
    p.add_argument("--lang")
    p.add_argument("--json", help="the report text; read from stdin when omitted")
    p.add_argument("--minutes", type=int, help="practice time; overrides the assistant's estimate")
    p.add_argument("--date", help="YYYY-MM-DD, if the practice was on another day")
    p.add_argument("--dry-run", action="store_true", help="only validate and summarise, save nothing")
    p.set_defaults(func=cmd_speaking_import)

    p = sub.add_parser("config-get", help="read a config file")
    p.add_argument("--lang")
    p.add_argument("--file", required=True, choices=["level-hours", "mastery-thresholds", "profile"])
    p.set_defaults(func=cmd_config_get)

    p = sub.add_parser("config-set-hours", help="override hours for one level transition")
    p.add_argument("--lang")
    p.add_argument("--transition", required=True, help='e.g. "B1->B2"')
    p.add_argument("--hours", type=float, required=True)
    p.set_defaults(func=cmd_config_set_hours)

    p = sub.add_parser("config-set-threshold", help="override an FSRS mastery threshold")
    p.add_argument("--lang")
    p.add_argument("--key", required=True, choices=["very_good_stability_days", "good_stability_days"])
    p.add_argument("--value", type=float, required=True)
    p.set_defaults(func=cmd_config_set_threshold)

    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
