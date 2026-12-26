---
name: nachhilfe-speaking-external
description: Voice practice with an outside assistant (ChatGPT voice), tracked in the plugin. Picks five words from the learner's deck and prepares the prompt to paste into the assistant; afterwards imports the JSON report the assistant gives (the words, the learner's sentences and their corrections, mistakes, repetitions, minutes) into the database. Use only when invoked as /nachhilfe-speaking-external.
disable-model-invocation: true
---

# nachhilfebot: speaking with an outside assistant

The learner practises **speaking** in ChatGPT voice and keeps the progress here.
The idea: for each word they build two sentences of their own, the assistant
corrects them and adds two new sentences of its own with the word, and all of
them are said aloud several times, so the learner collects sentence patterns
they can reuse in real conversations.

**The plugin does the parts that must not drift: it picks the words, writes the
exact prompt, checks the report that comes back and does all the counting.
You only present things, relay problems and give a short coaching remark.**
Never compute a number yourself, never edit the learner's report or sentences,
and never change the prompt: show it exactly as the plugin returns it.

The plugin sends nothing anywhere. The learner copies the prompt themselves;
it contains only the planned words (no name, no profile data).

## 1. Read standing preferences

```bash
LANG_DIR=$(PYTHONPATH="${CLAUDE_PLUGIN_ROOT}/scripts" python3 -m nachhilfe paths | python3 -c "import json,sys; print(json.load(sys.stdin)['lang_dir'])")
cat "$LANG_DIR/CUSTOM_PROMPTS.md"
```

## 2. Which step is this?

- The learner's message contains a pasted JSON report (a code block with
  `session_id` and `words`): go to **step 5**.
- Otherwise: **step 3**. (Asked "how does this work?": explain the flow in
  four lines first: words and prompt from here, practice in ChatGPT, say
  "JSON" there at the end, paste the report here.)

## 3. Plan the words

```bash
PYTHONPATH="${CLAUDE_PLUGIN_ROOT}/scripts" python3 -m nachhilfe speaking-plan
```

Optional: `--count <N>` if the learner wants more or fewer than five words,
`--new` to throw away an open plan and pick new words.

If `resumed` is true, say that this is the plan from `created` that has not
been imported yet, and offer `--new` if they would rather start over.

Show the words as a table: number, German word, English meaning, level and
how often it was practised by voice before (`practiced_times`). Words are
chosen by need: weak words (many `again`/`hard`), words never practised by
voice, a mix of nouns and verbs. Then ask if they want to swap any word:

```bash
PYTHONPATH="${CLAUDE_PLUGIN_ROOT}/scripts" python3 -m nachhilfe speaking-swap --card-id "<id of the word to replace>"
```

(`--to <card id>` puts a specific card in its place.) The result has the new
plan and a new `prompt`; show the table again.

## 4. Hand over the prompt

When the learner is happy with the words, print `prompt` **verbatim** in one
code block, and below it say, briefly:

1. Paste it as the first message of a new ChatGPT chat, then start voice mode
   in that chat. Test once whether the assistant follows the keywords; if it
   does not, tell me what happened and we adjust the prompt.
2. During the practice: say **"{finish_keyword}"** when you have made your
   two sentences, **"{help_keyword}"** if you cannot think of one and want a
   sample sentence.
3. At the end, switch to text chat, type **"{report_keyword}"**, and paste the
   answer (the JSON block) here. If you practised for a different time than
   the assistant estimates, you can tell me the real minutes then.

(Use the actual keywords from the plan result.) Then stop and wait; do not
start practising yourself.

## 5. Check the report

When the learner pastes the report, send it **exactly as pasted** (do not fix
or reformat it). Use a quoted heredoc:

```bash
PYTHONPATH="${CLAUDE_PLUGIN_ROOT}/scripts" python3 -m nachhilfe speaking-import --dry-run <<'SPEAKING_REPORT_END'
<the pasted text, unchanged>
SPEAKING_REPORT_END
```

- If `ok` is false, tell the learner in plain words what is wrong (`errors`)
  and ask them to send those lines back to ChatGPT ("fix the JSON: ...") and
  paste the corrected report. Do not repair it yourself.
- If `ok` is true, show a short preview from `summary`: words practised,
  sentences by status (accepted / corrected / word_not_usable / model_used),
  repetitions, the most frequent error types, the recall results, and any
  `warnings` (for example a word that was not found in its sentence: mention
  it neutrally, it can be an inflected form). **Do not ask the learner to
  confirm the minutes**: take the assistant's `minutes_estimate` as it is (the
  learner asked for this) and go straight to step 6 in the same reply. Only if
  the report has no `minutes_estimate` (`minutes` is `null`), ask once for the
  practice time. If the learner states real minutes themselves, use those.

## 6. Save

Same command without `--dry-run`, with the minutes from the report, or the learner's own figure if they gave one (and `--date
YYYY-MM-DD` only if the practice was on another day):

```bash
PYTHONPATH="${CLAUDE_PLUGIN_ROOT}/scripts" python3 -m nachhilfe speaking-import --minutes <N> <<'SPEAKING_REPORT_END'
<the same pasted text>
SPEAKING_REPORT_END
```

Then, from the result and without recomputing anything:

- one line: saved, `<minutes>` minutes added to the study hours;
- `summary`: the error types of this session and, from `totals.top_errors`,
  the ones that keep coming back;
- up to three **templates** worth remembering (the `frame` values of the
  report, or corrected sentences if there are no frames), so the learner can
  say them again tomorrow;
- words whose recall was `hesitated` or `failed`, with a hint to look at them
  in `/nachhilfe-vocab`; speaking practice never changes the review schedule
  of a card.

Keep it short; the details are in `/nachhilfe-status` (the Speaking section).
