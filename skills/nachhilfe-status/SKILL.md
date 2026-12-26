---
name: nachhilfe-status
description: Show the learner's current progress toward their aim level, current streak, recent sessions, and per-discipline performance (vocabulary mastery breakdown, reading/writing/grammar/translate/dialog score trends). Use when the learner asks "how am I doing", "show my progress", "status", "what's my streak", or invokes /nachhilfe-status. Read-only, safe to auto-invoke.
disable-model-invocation: false
---

# nachhilfebot: status

Run:

```bash
PYTHONPATH="${CLAUDE_PLUGIN_ROOT}/scripts" python3 -m nachhilfe status
```

This returns one JSON report with every number already computed. **Render
it exactly as given — do not recompute, round differently, or re-derive any
number yourself.** Your only job here is formatting/presentation.

If it errors because no profile exists yet, tell the learner to run
`/nachhilfe-init` first.

## Layout

1. **Progress toward aim level** — show `progress.bar` verbatim as the
   progress bar, followed by: `"<hours_done> hours done, <hours_left> hours
   left"` (use `progress.hours_done` / `progress.hours_left` exactly).

   Directly after it, show the study-time chart: `progress_chart.caption` as
   a one-line caption (its dates are already in the learner's day.month.year
   format), then `progress_chart.lines` **verbatim,
   one per line, inside a plain code block** (the characters only line up in
   a monospaced block; never redraw, trim or re-scale them). The line starts
   at 0 on the first day and rises with every logged session; its top row is
   the current total (`progress_chart.total_hours`). If `total_hours` is 0,
   say that no sessions are logged yet instead of showing the flat chart.
2. **Streak** — `streak.current` days (mention `streak.longest` too if it's
   different from current, e.g. "current streak: 3 days, best: 12 days").
3. **Last 10 sessions** — table from `last_sessions`: date, type, minutes,
   score. Keep the JSON order (most recent on top); don't show `logged_at`.
4. **Last 10 active days** — table from `active_days`: date, session count,
   total minutes. Keep the JSON order (most recent on top).
5. **Vocabulary mastery** — from `vocab_mastery`: counts for `very_good`,
   `good`, `in_learning`. Directly under the counts, add one explanatory
   line built from `mastery_thresholds`, e.g.: "Very good = FSRS stability
   ≥ {very_good_stability_days} days, good = ≥ {good_stability_days} days,
   in learning = below that or not yet reviewed." Pull the numbers from the
   JSON, never hardcode 21/7 — the learner can change these via
   `/nachhilfe-config`.

   Then add the review workload from `vocab_due_forecast` (three entries:
   today, tomorrow, the day after): "Words to practise: today <count>,
   tomorrow <count>, day after tomorrow <count>" (dates in day.month.year).
   Today also includes new and overdue cards; later days only the cards
   falling due on exactly that day.
6. **Reading** — `reading.average_last_5` (as a %), then the table from
   `reading.history` (each row is either a single date, a week, or a
   month — the `period` field already tells you which; just label the
   column "Date/Week/Month" generically as "Period"). Every history table
   (reading, writing, grammar, translation, dialog) is already sorted newest
   first: keep the JSON order.
7. **Writing** — same shape as reading, using `writing.average_last_5` and
   `writing.history` (score out of 10, per `RUBRIC.md` at the plugin root).
8. **Grammar** — `grammar.average_last_5`, `grammar.history`, and
   `grammar.weak_topics` (topic name + mistake count) as a short "topics to
   work on" list — mention these are candidates for `/nachhilfe-grammar`'s
   weak-topic mode.
9. **Translation** — same shape as writing, using `translate.average_last_5`
   and `translate.history` (score out of 10, computed by the plugin from the
   per-sentence grades out of 10 of `/nachhilfe-translate`).
10. **Dialog** — same shape as translation, using `dialog.average_last_5`
   and `dialog.history` (score out of 10, the average of the per-answer
   grades of `/nachhilfe-dialog`).
11. **Speaking** — from `speaking` (voice practice done with an outside
   assistant via `/nachhilfe-speaking-external`; it has no score). If
   `sessions` is 0, say that no speaking sessions are logged yet. Otherwise
   show: sessions and total minutes, words practised, sentences (of which
   `own_sentences` made by the learner), and `accepted_share` (% of the
   learner's own sentences that needed no correction). Then the most frequent
   mistake types (`top_errors`, with counts), the sentence templates used more
   than once (`top_frames`, only if there are any) and a small table from
   `recent` (date, minutes, words, sentences). Keep the JSON order (newest
   first). Speaking minutes are already part of the study hours, streak and
   session tables above.

If a discipline has no sessions yet (`average_last_5` is `null`, `history`
is empty), say so plainly rather than showing an empty table.

12. **Available commands** — end every `/nachhilfe-status` report with a
   list of all plugin commands and a one-line description of each:

   - `/nachhilfe-init` — set up or reconfigure a learner profile (native
     language(s), target language, current/aim CEFR level, timeframe).
   - `/nachhilfe-status` — this report: progress, streak, sessions, and
     per-discipline performance.
   - `/nachhilfe-vocab` — FSRS-scheduled vocabulary review/learning
     session (native → target production).
   - `/nachhilfe-vocab-edit-native` — change the native-language word of
     one of your latest vocab cards.
   - `/nachhilfe-writing` — exam-style writing task, graded against the
     shared rubric.
   - `/nachhilfe-reading` — level-appropriate reading text with
     comprehension questions, scored as a percentage.
   - `/nachhilfe-grammar` — grammar practice, either a random topic or one
     targeting past mistakes.
   - `/nachhilfe-translate` — translate sentences from your native language,
     built around the words and grammar topics you fail most.
   - `/nachhilfe-dialog` — practise real-life conversations: the bot plays
     a random everyday situation, you answer short and direct, each answer
     graded out of 10.
   - `/nachhilfe-speaking-external` — voice practice with ChatGPT: five
     words from your deck and a prompt to paste in; afterwards the report
     (your sentences, corrections, mistakes, minutes) is imported here.
   - `/nachhilfe-config` — view or change settings (hours per level
     transition, FSRS mastery thresholds).
