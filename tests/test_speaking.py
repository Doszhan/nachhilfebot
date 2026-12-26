"""/nachhilfe-speaking-external: word choice, prompt, report validation, import, status."""
import io
import json
import random
from contextlib import redirect_stdout
from datetime import date, timedelta

import pytest

from nachhilfe import cli, speaking


# ---------------------------------------------------------------- pure logic

def card(cid, target, native, lapses=0, stability=30.0, reps=3, **extra):
    return {"id": cid, "target_word": target, "native_word": native, "level": "B2",
            "lapses": lapses, "stability": stability, "reps": reps, **extra}


NOUN_A = card("n1", "der Aufwand (kein Plural)", "the effort")
NOUN_B = card("n2", "die Schicht, die Schichten", "the shift")
NOUN_C = card("n3", "das Budget, die Budgets", "the budget")
VERB_A = card("v1", "sich abzeichnen", "to emerge")
VERB_B = card("v2", "einhalten", "to comply with")
VERB_C = card("v3", "auswerten", "to evaluate")
ALL = [NOUN_A, NOUN_B, NOUN_C, VERB_A, VERB_B, VERB_C]
TODAY = date(2026, 12, 25)


def spoken(card_id, day, sentences=1, status="accepted"):
    return {"session_id": f"sp-{card_id}-{day}", "date": day, "minutes": 10, "not_practised": [],
            "words": [{"card_id": card_id, "target_word": "x", "native_word": "y", "level": "B2",
                       "recall": None,
                       "sentences": [{"mine": "m", "status": status, "corrected": "c", "frame": None,
                                      "errors": [], "repetitions": 3}] * sentences}]}


def test_core_word_strips_article_sich_notes_and_plural():
    assert speaking.core_word("der Aufwand (kein Plural)") == "aufwand"
    assert speaking.core_word("die Schicht, die Schichten") == "schicht"
    assert speaking.core_word("sich einigen (auf)") == "einigen"
    assert speaking.core_word("abweichen (von)") == "abweichen"


@pytest.mark.parametrize("word, text, expected", [
    ("der Aufwand (kein Plural)", "Der Aufwand für die Reparatur ist hoch.", True),
    ("das Vorurteil, die Vorurteile", "Es gibt viele Vorurteile.", True),
    ("sich abzeichnen", "Es zeichnet sich eine Lösung ab.", True),
    ("aufhängen", "Sie hängt die Wäsche auf dem Balkon auf.", True),  # separable verb
    ("die Strategie, die Strategien", "Das Wetter ist schön.", False),
])
def test_word_in_text_is_a_loose_inflection_aware_check(word, text, expected):
    assert speaking.word_in_text(word, text) is expected


def test_never_spoken_words_beat_recently_spoken_ones():
    data = {"sessions": [spoken("n1", (TODAY - timedelta(days=1)).isoformat())]}
    ranked = speaking.rank_cards(ALL, data, TODAY, random.Random(1), set())
    assert ranked[-1]["id"] == "n1"  # practised yesterday: last


def test_words_practised_in_the_last_days_only_fill_up_when_nothing_else_is_left():
    weak = card("w", "der Weak", "w", lapses=9, stability=1.0)  # would rank first by need
    fresh = [card(f"f{i}", f"der F{i}", "f") for i in range(3)]
    data = {"sessions": [spoken("w", (TODAY - timedelta(days=1)).isoformat())]}
    assert [c["id"] for c in speaking.rank_cards([weak, *fresh], data, TODAY, random.Random(1), set())][-1] == "w"
    old = {"sessions": [spoken("w", (TODAY - timedelta(days=10)).isoformat())]}
    assert speaking.rank_cards([weak, *fresh], old, TODAY, random.Random(1), set())[0]["id"] == "w"
    plan = speaking.build_plan([weak], data, TODAY, random.Random(1), 5)  # nothing else: it is used anyway
    assert [w["card_id"] for w in plan["words"]] == ["w"]


def test_weak_words_come_first():
    cards = [card("a", "der Weak", "w", lapses=4, stability=2.0), card("b", "der Strong", "s")]
    assert [c["id"] for c in speaking.rank_cards(cards, {"sessions": []}, TODAY, random.Random(1), set())] == ["a", "b"]


def test_unreviewed_and_hidden_cards_are_never_picked():
    cards = [card("a", "der A", "a", reps=0), card("b", "der B", "b", suppressed=True), card("c", "der C", "c")]
    assert [c["id"] for c in speaking.rank_cards(cards, {"sessions": []}, TODAY, random.Random(1), set())] == ["c"]


def test_a_plan_mixes_nouns_and_verbs():
    for seed in range(20):
        plan = speaking.build_plan(ALL, {"sessions": []}, TODAY, random.Random(seed), 5)
        kinds = [w["kind"] for w in plan["words"]]
        assert len(kinds) == 5 and 2 <= kinds.count("noun") <= 3 and 2 <= kinds.count("verb") <= 3


def test_the_cap_is_lifted_when_one_kind_runs_out():
    nouns = [NOUN_A, NOUN_B, NOUN_C, card("n4", "die Frist", "x"), card("n5", "der Plan", "y")]
    plan = speaking.build_plan(nouns, {"sessions": []}, TODAY, random.Random(1), 5)
    assert len(plan["words"]) == 5


def test_a_plan_is_reproducible_with_a_seed_and_needs_reviewed_words():
    assert speaking.build_plan(ALL, {"sessions": []}, TODAY, random.Random(7)) == \
        speaking.build_plan(ALL, {"sessions": []}, TODAY, random.Random(7))
    with pytest.raises(ValueError, match="no reviewed words"):
        speaking.build_plan([card("a", "der A", "a", reps=0)], {"sessions": []}, TODAY, random.Random(1))


def test_the_prompt_carries_words_keywords_and_the_fixed_lists():
    plan = speaking.build_plan(ALL, {"sessions": []}, TODAY, random.Random(3), 5)
    prompt = speaking.build_prompt(plan, "B1")
    assert plan["session_id"] in prompt and "Закончили" in prompt and "Пример" in prompt
    for word in plan["words"]:
        assert f"[{word['card_id']}] {word['target_word']}" in prompt
    for status in speaking.STATUSES:
        assert status in prompt
    for error_type in speaking.ERROR_TYPES:
        assert error_type in prompt
    assert "ONLY one JSON code block" in prompt and "3 times" in prompt


# ---------------------------------------------------------------- report checks

PLAN = {"session_id": "sp-1", "created": "2026-12-25", "words": [
    {"card_id": "n1", "target_word": "der Aufwand (kein Plural)", "native_word": "the effort", "level": "B2", "kind": "noun"},
    {"card_id": "v1", "target_word": "sich abzeichnen", "native_word": "to emerge", "level": "B2", "kind": "verb"},
]}


def sentence(**over):
    base = {"mine": "Der Aufwand ist hoch.", "status": "accepted", "corrected": "Der Aufwand ist hoch.",
            "frame": "Der Aufwand ist ___", "errors": [], "repetitions": 3}
    return {**base, **over}


def report(**over):
    base = {"session_id": "sp-1", "minutes_estimate": 20, "words": [
        {"card_id": "n1", "word": "der Aufwand", "sentences": [sentence()], "recall": "ok"},
        {"card_id": "v1", "word": "sich abzeichnen", "sentences": [
            sentence(mine="Es zeichnet ab eine Lösung.", status="corrected",
                     corrected="Es zeichnet sich eine Lösung ab.", errors=["reflexive", "word_order"])], "recall": "hesitated"},
    ]}
    return {**base, **over}


def test_a_good_report_validates_and_is_summarised():
    clean, errors, warnings = speaking.validate_report(report(), PLAN)
    assert errors == [] and warnings == [] and clean["not_practised"] == []
    summary = speaking.session_summary(clean)
    assert summary["words_practised"] == 2 and summary["sentences"] == 2
    assert summary["by_status"]["accepted"] == 1 and summary["by_status"]["corrected"] == 1
    assert summary["repetitions"] == 6 and summary["recall"] == {"ok": 1, "hesitated": 1, "failed": 0}
    assert sorted(summary["errors"]) == [["reflexive", 1], ["word_order", 1]]


def test_a_report_for_another_session_or_unknown_word_is_refused():
    _, errors, _ = speaking.validate_report(report(session_id="sp-OTHER"), PLAN)
    assert any("another session" in e for e in errors)
    bad = report(words=[{"card_id": "zzz", "sentences": []}])
    _, errors, _ = speaking.validate_report(bad, PLAN)
    assert any("not one of this session's words" in e for e in errors)


@pytest.mark.parametrize("change, fragment", [
    ({"status": "fine"}, "status must be one of"),
    ({"status": "corrected", "corrected": ""}, "needs a 'corrected' sentence"),
    ({"mine": ""}, "'mine' is empty"),
    ({"errors": ["grammar"]}, "errors must be a list from"),
    ({"repetitions": "3"}, "repetitions must be a whole number"),
])
def test_bad_sentences_are_named_precisely(change, fragment):
    bad = report(words=[{"card_id": "n1", "sentences": [sentence(**change)]}])
    clean, errors, _ = speaking.validate_report(bad, PLAN)
    assert clean is None and any(fragment in e for e in errors)


def test_a_model_sample_needs_no_own_sentence_and_an_unusable_word_needs_no_correction():
    ok = report(words=[{"card_id": "n1", "sentences": [
        sentence(mine="", status="model_used", corrected="Der Aufwand lohnt sich."),
        sentence(mine="Ich Aufwand gestern.", status="word_not_usable", corrected="", errors=["word_order"]),
    ]}])
    clean, errors, warnings = speaking.validate_report(ok, PLAN)
    assert errors == [] and clean["words"][0]["sentences"][1]["corrected"] is None
    assert not any("not found" in w for w in warnings)  # unusable sentences are not checked


def test_a_word_missing_from_a_sentence_is_only_a_warning_and_missing_words_are_noted():
    odd = report(words=[{"card_id": "n1", "sentences": [
        sentence(mine="Das Wetter ist schön.", corrected="Das Wetter ist schön.")]}])
    clean, errors, warnings = speaking.validate_report(odd, PLAN)
    assert errors == [] and any("was not found" in w for w in warnings)
    assert clean["not_practised"] == ["sich abzeichnen"]
    assert any("Not in the report" in w for w in warnings)


def test_parse_report_survives_code_fences_and_chatter():
    text = "Here you go:\n```json\n" + json.dumps(report()) + "\n```\nGood luck!"
    parsed, problem = speaking.parse_report(text)
    assert problem is None and parsed["session_id"] == "sp-1"
    assert speaking.parse_report("")[1] and speaking.parse_report("no json here")[1]
    assert "not valid" in speaking.parse_report("{oops}")[1]


def test_status_summary_counts_minutes_accept_share_errors_and_repeated_frames():
    assert speaking.status_summary({"sessions": []})["accepted_share"] is None
    first = spoken("n1", "2026-12-20", sentences=2)
    second = spoken("n2", "2026-12-24", sentences=1, status="corrected")
    first["words"][0]["sentences"] = [dict(s, frame="Der ___ ist ___", errors=["article"]) for s in first["words"][0]["sentences"]]
    summary = speaking.status_summary({"sessions": [first, second]})
    assert summary["sessions"] == 2 and summary["minutes"] == 20 and summary["words_practised"] == 2
    assert summary["sentences"] == 3 and summary["accepted_share"] == 67
    assert summary["top_errors"] == [["article", 2]] and summary["top_frames"] == [["Der ___ ist ___", 2]]
    assert [r["date"] for r in summary["recent"]] == ["2026-12-24", "2026-12-20"]  # newest first


# ---------------------------------------------------------------- CLI flow

@pytest.fixture(autouse=True)
def isolated_root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


def run(*args):
    out = io.StringIO()
    with redirect_stdout(out):
        cli.main(list(args))
    text = out.getvalue().strip()
    return json.loads(text) if text else None


def fail(*args) -> str:
    with pytest.raises(SystemExit) as info:
        run(*args)
    return str(info.value)


@pytest.fixture
def learner():
    run("init", "--native", "ru", "--target-language", "de",
        "--current-level", "B1", "--aim-level", "B2", "--target-date", "2027-06-01")
    for target, native in [("der Aufwand (kein Plural)", "the effort"), ("die Schicht, die Schichten", "the shift"),
                           ("das Budget, die Budgets", "the budget"), ("sich abzeichnen", "to emerge"),
                           ("einhalten", "to comply with"), ("auswerten", "to evaluate")]:
        card_id = run("vocab-add", "--native-word", native, "--target-word", target, "--level", "B2")["id"]
        run("vocab-review", "--card-id", card_id, "--rating", "good")


def real_report(plan, minutes=20):
    return {"session_id": plan["session_id"], "minutes_estimate": minutes, "words": [
        {"card_id": w["card_id"], "word": w["target_word"], "recall": "ok", "sentences": [
            {"mine": w["target_word"].split()[-1], "status": "accepted",
             "corrected": w["target_word"].split()[-1], "frame": None, "errors": [], "repetitions": 3}]}
        for w in plan["words"]
    ]}


def feed(monkeypatch, payload):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    monkeypatch.setattr("sys.stdin", io.StringIO(text))


def test_plan_opens_a_session_and_a_second_call_resumes_it(learner):
    first = run("speaking-plan", "--seed", "3")
    assert first["resumed"] is False and len(first["words"]) == speaking.DEFAULT_COUNT
    assert first["level"] == "B1" and first["finish_keyword"] == "Закончили"
    assert first["session_id"] in first["prompt"]
    again = run("speaking-plan")
    assert again["resumed"] is True and again["words"] == first["words"]
    fresh = run("speaking-plan", "--new", "--seed", "9", "--count", "3")
    assert fresh["resumed"] is False and len(fresh["words"]) == 3


def test_swap_replaces_one_word_and_rebuilds_the_prompt(learner):
    plan = run("speaking-plan", "--seed", "3", "--count", "4")
    out = plan["words"][0]["card_id"]
    swapped = run("speaking-swap", "--card-id", out, "--seed", "1")
    ids = [w["card_id"] for w in swapped["words"]]
    assert out not in ids and len(ids) == len(set(ids)) == 4
    assert out not in swapped["prompt"] and swapped["session_id"] == plan["session_id"]
    assert "not in the planned session" in fail("speaking-swap", "--card-id", out)
    spare = next(c["id"] for c in run("vocab-recent", "--limit", "10") if c["id"] not in ids)
    assert any(w["card_id"] == spare for w in run("speaking-swap", "--card-id", ids[0], "--to", spare)["words"])


def test_import_needs_a_plan_and_a_valid_report(learner, monkeypatch):
    feed(monkeypatch, "{}")
    assert "No speaking session is planned" in fail("speaking-import")
    plan = run("speaking-plan", "--seed", "3")
    feed(monkeypatch, "not json")
    assert "Not imported" in fail("speaking-import")
    feed(monkeypatch, real_report(plan) | {"session_id": "sp-other"})
    assert "another session" in fail("speaking-import")


def test_dry_run_saves_nothing_and_reports_problems(learner, monkeypatch):
    plan = run("speaking-plan", "--seed", "3")
    feed(monkeypatch, real_report(plan))
    preview = run("speaking-import", "--dry-run")
    assert preview["ok"] is True and preview["minutes"] == 20 and preview["summary"]["sentences"] == 5
    assert run("status")["speaking"]["sessions"] == 0
    feed(monkeypatch, real_report(plan) | {"session_id": "nope"})
    assert run("speaking-import", "--dry-run")["ok"] is False


def test_import_saves_logs_the_session_and_closes_the_plan(learner, monkeypatch):
    plan = run("speaking-plan", "--seed", "3")
    feed(monkeypatch, real_report(plan))
    done = run("speaking-import", "--minutes", "25")  # the learner's own figure wins
    assert done["ok"] is True and done["session"]["type"] == "speaking" and done["session"]["minutes"] == 25
    assert done["totals"]["sessions"] == 1 and done["totals"]["words_practised"] == 5
    status = run("status")
    assert status["speaking"]["minutes"] == 25 and status["speaking"]["sentences"] == 5
    assert status["last_sessions"][0]["type"] == "speaking"
    assert status["progress"]["hours_done"] >= round(25 / 60, 2)  # counts toward the hours
    feed(monkeypatch, real_report(plan))
    assert "No speaking session is planned" in fail("speaking-import")  # plan is closed: no double import


def test_the_same_session_cannot_be_imported_twice(learner, monkeypatch):
    plan = run("speaking-plan", "--seed", "3")
    feed(monkeypatch, real_report(plan))
    run("speaking-import")
    # a plan that reuses the finished session id (e.g. restored by hand) is still refused
    from nachhilfe import db
    db.save_db("speaking-plan", plan, "de")
    feed(monkeypatch, real_report(plan))
    assert "already imported" in fail("speaking-import")


def test_minutes_are_required_somewhere_and_bounded(learner, monkeypatch):
    plan = run("speaking-plan", "--seed", "3")
    no_estimate = real_report(plan)
    del no_estimate["minutes_estimate"]
    feed(monkeypatch, no_estimate)
    assert "Pass --minutes" in fail("speaking-import")
    feed(monkeypatch, no_estimate)
    assert "between 1 and" in fail("speaking-import", "--minutes", "500")
    feed(monkeypatch, no_estimate)
    assert run("speaking-import", "--minutes", "12")["session"]["minutes"] == 12


def test_practised_words_drop_down_the_next_plan(learner, monkeypatch):
    plan = run("speaking-plan", "--seed", "3", "--count", "3")
    feed(monkeypatch, real_report(plan))
    run("speaking-import")
    nxt = run("speaking-plan", "--seed", "3", "--count", "3")
    assert not {w["card_id"] for w in plan["words"]} & {w["card_id"] for w in nxt["words"]}
    assert all(w["practiced_times"] == 0 for w in nxt["words"])


def test_speaking_does_not_touch_the_fsrs_schedule(learner, monkeypatch):
    before = {c["id"]: (c["due"], c["stability"], c["reps"]) for c in json.loads(
        open("nachhilfe/de/vocab.json").read())["cards"]}
    plan = run("speaking-plan", "--seed", "3")
    feed(monkeypatch, real_report(plan))
    run("speaking-import")
    after = {c["id"]: (c["due"], c["stability"], c["reps"]) for c in json.loads(
        open("nachhilfe/de/vocab.json").read())["cards"]}
    assert before == after


def test_the_prompt_wording_is_pinned():
    """The prompt is fixed text built from constants: a change must be deliberate."""
    plan = speaking.build_plan(ALL, {"sessions": []}, TODAY, random.Random(3), 5)
    prompt = speaking.build_prompt(plan, "B1")
    assert "Помоги" not in prompt
    assert speaking.SENTENCES_PER_WORD == 2 and speaking.MODEL_SENTENCES == 2
    assert "I make 2 sentences with it" in prompt
    assert "ONE AT A TIME, never two at once" in prompt and "NEW sentence number 1 of your own" in prompt
    assert "\n5. Name" not in prompt and "variation" not in prompt
    assert "FOR EACH WORD:\n1. " in prompt and "\n4. Drill" in prompt
    # the same plan always gives the same text
    assert speaking.build_prompt(plan, "B1") == prompt


def test_participles_and_ablaut_are_found_in_sentences():
    assert speaking.word_in_text("bestehen (auf)", "Mein Freund hat darauf bestanden, dass wir gehen.")
    assert speaking.word_in_text("sich herausstellen", "Es hat sich herausgestellt, dass es stimmt.")
    assert speaking.word_in_text("sich herausstellen", "Es stellt sich heraus, dass es stimmt.")
    assert not speaking.word_in_text("sich herausstellen", "Ich gehe heute einkaufen.")


def test_recall_on_sentences_becomes_the_words_worst_recall():
    plan = {"session_id": "sp-1", "words": [{"card_id": "a1", "target_word": "das Verhalten", "native_word": "behavior", "level": "B2"}]}
    sent = lambda r: {"mine": "Das Verhalten ist gut.", "status": "accepted", "errors": [], "repetitions": 3, "recall": r}
    report = {"session_id": "sp-1", "words": [{"card_id": "a1", "word": "x", "sentences": [sent("ok"), sent("hesitated"), sent("ok")]}]}
    clean, errors, _ = speaking.validate_report(report, plan)
    assert not errors and clean["words"][0]["recall"] == "hesitated"
    report["words"][0]["recall"] = "ok"  # an explicit word-level value wins
    clean, _, _ = speaking.validate_report(report, plan)
    assert clean["words"][0]["recall"] == "ok"


def test_the_prompt_asks_for_german_with_english_only_as_a_single_translation():
    plan = speaking.build_plan(ALL, {"sessions": []}, TODAY, random.Random(3), 5)
    prompt = speaking.build_prompt(plan, "B1")
    assert "speak ONLY German" in prompt and "ONCE right after that sentence" in prompt
    assert "Explanations in English" not in prompt and "short English line" not in prompt
    assert "explanation in German" in prompt
