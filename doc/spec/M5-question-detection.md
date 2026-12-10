# M5 — Question Detection, Turn Merging and Rolling Context

**Product:** Meeting Copilot
**Milestone:** M5 — Questions + context
**Source of truth:** `doc/meeting-copilot-plan.md` (sections 2, 4.4, 4.5, 5, 7, 8)
**Foundation:** `doc/spec/M0-python-application-skeleton.md`, `doc/spec/M1-audio.md`, `doc/spec/M3-local-stt.md` and the existing implementation (M0–M4)
**Target platform:** Windows 10 x64 (the M5 core is pure Python and also runs on any OS)
**Python:** 3.11
**Status:** DRAFT implementation specification for GitHub Copilot — see "Inspection basis" first

---

## 0. Inspection basis (read this first)

This draft was written from the sources below. Anything not listed was **not read** and is marked **[VERIFY]** wherever the spec depends on it. Increment 5.0 exists to close those gaps before any code is written.

| Source | Status |
|---|---|
| Original plan `meeting-copilot-plan.md` | **Read in full** (project copy; the M3 spec says the repository copy is `doc/meeting-copilot-plan.md`) |
| Repository root listing, `README.md` | **Read** (main branch, 10 commits) |
| `config.toml` | **Read** |
| `doc/spec/M3-local-stt.md` | **Read in full** |
| `doc/spec/M0-…`, `M1-audio.md`, M2 and M4 specs | **Not read** (only their names, as referenced by the M3 spec; M2/M4 file names unknown) |
| `src/copilot/**` (events, event bus, core, stt, audio, config), `tests/`, `tools/`, `pyproject.toml`, `.gitignore`, `batch-report.yaml`, `checkpoints/` | **Not read** — GitHub directory pages were not accessible to the tool used |

**Path correction:** the task refers to `specification/`. The repository stores specs in **`doc/spec/`**; the plan is referenced as `doc/meeting-copilot-plan.md`. This spec is to be committed as `doc/spec/M5-question-detection.md`.

### Repository facts taken from what was read

- Layout: `checkpoints/`, `doc/`, `knowledge/`, `prompts/`, `src/copilot/`, `tests/`, `tools/`, `.env.example`, `.gitignore`, `README.md`, `batch-report.yaml`, `config.toml`, `pyproject.toml`.
- README states question detection, LLM and overlay are **not implemented**. Its intro paragraph still says "M3 adds…" although it also documents M2 (Deepgram) and M4 (STT manager, usage ledger, `switch_backend`); the M5 handover must correct that.
- Existing events named by the M3 spec: `TranscriptPartial`, `TranscriptFinal`, `StatusChanged`, `ErrorEvent` (fields must not change). `TranscriptFinal` carries `text`, `lang`, `t_start`, `t_end`; `t_start`/`t_end` are **stream-time seconds since `start()`**, excluding pre-roll and trailing silence. `QuestionDetected` and `Answer*` events are listed in the plan; whether they already exist in `events.py` is **[VERIFY]**.
- EventBus is synchronous and thread-safe; handlers run on the publisher's thread. STT publishes from the asyncio loop thread.
- `config.toml` already contains `[detect] mode = "questions"`, `merge_window_s = 1.5`, and `[llm] context_turns = 6`. It also sets `stt.language = "uk"` (the plan example uses `pl`); do not change it. Whether `config.py` already validates the `detect` keys and `llm.context_turns` is **[VERIFY]**. README says unknown keys are rejected, so they are presumably accepted.
- Logging rule inherited from M0–M4: transcript text, audio and secrets are never written to application logs.
- Lazy-import rule inherited from M3: `python -m copilot` and M0/M1 tests must not import heavy optional packages. M5 adds none.

---

## 1. Purpose

M5 turns the stream of `TranscriptFinal` events into **answerable questions** and keeps a **rolling conversation context** for the LLM.

At the end of M5 a developer can:

1. feed sentences (or a WAV through the existing STT) in `pl`, `en`, `ru` or `uk` and see `QuestionDetected` events only where the other side asked something;
2. see consecutive finals split by short pauses merged into one question;
3. force an answer for the last utterance(s) through a manual trigger API (hotkey wiring is M7);
4. get, for any question, the previous `llm.context_turns` turns as provider-neutral context for M6.

M5 does **not** call an LLM and does **not** show anything in a UI.

## 2. Scope

### Included
- Question detector for four languages (pure functions, data-driven word lists).
- Turn merging with `detect.merge_window_s`, plus the flush timer.
- Trigger modes `questions` and `answer_all`; manual trigger API.
- Duplicate/"clearly different" gate for the plan's cooldown rule.
- Rolling context store (`THEM:` turns) with a history query for M6.
- `QuestionDetected` event (and the minimal field additions in 5.3 if the owner approves).
- Sentence-table unit tests, merge/timing tests, context tests.
- A developer tool to run detection on text or WAV, README section, handover.

### Excluded
- Claude/Anthropic calls, prompts, prompt caching, answer cancellation itself (M6). M5 only exposes the signals M6 needs.
- UI, hotkeys, tray (M7). M5 exposes `trigger_manual()`.
- Session JSONL log and end-to-end latency harness (M8). M5 logs only durations.
- `ME:` microphone turns (plan §12, "later"). The context type already carries a speaker field so this needs no redesign.
- Automatic language detection, cross-language detection, diarization, embeddings/knowledge search.
- Any change to STT behavior or to the fields of existing events.

## 3. Source-plan decisions to preserve

| Concern | Decision (plan §4.4–4.5) |
|---|---|
| Trigger input | **final** utterances only, never partials |
| Triggers | (1) ends with `?`; (2) starts with / contains a question word or phrase from per-language lists; (3) `answer_all` mode: any utterance ≥ N words; (4) manual |
| `QuestionDetected.reason` | `punctuation` \| `keyword` \| `manual` \| `all` |
| Merging | consecutive finals within ~1.5 s become one question |
| Cooldown | ignore new triggers while an answer is streaming unless the new question is clearly different; a new question cancels the old answer |
| Context | last ~6 utterances labeled `THEM:` (`ME:` later) + the current question; configurable via `llm.context_turns` |
| Done when (plan §7, M5) | unit tests pass on a sentence table; correct triggers on sample calls |
| Layout | `detect/question.py`, `llm/context.py` (plan §3) |

## 4. Decisions adopted for M5

| # | Decision | Consequence |
|---|---|---|
| D1 | Question text is the **whole merged turn**, not an extracted sentence | The LLM keeps the surrounding sentence; sentence splitting is used only for classification |
| D2 | Keyword rule = question word at **sentence start** (after fillers) or a listed **phrase anywhere**; "contains" for single words is *not* used | Avoids "I know how it works" firing. Recall is still favored; known false positives are documented, not hidden |
| D3 | A merged turn ending in `?` is flushed **immediately**; any other turn waits `merge_window_s` | Keeps the plan's latency target (merge window would otherwise add 1.5 s to every question) |
| D4 | Detection uses the **session language** (`TranscriptFinal.lang`, falling back to `stt.language`) only | Matches the fixed-language design; no cross-language matching |
| D5 | `answer_all` minimum word count is a **named constant** (`ANSWER_ALL_MIN_WORDS = 4`) | The plan gives only "N words" and the existing config has no key for it; no new config key is introduced |
| D6 | No new configuration keys | Uses `detect.mode`, `detect.merge_window_s`, `llm.context_turns`, `stt.language` |
| D7 | Context lives in memory only, is cleared on session stop, and is never logged | Consistent with the privacy rules |
| D8 | M5 adds `llm/__init__.py` and `llm/context.py` only; no `anthropic` import anywhere in M5 | M6 owns the client |

### Open decisions for the repository owner (agent must ask, not guess)

- **O1 — Event fields.** The plan defines `QuestionDetected(text, reason)`. M6 needs a stable id to cancel and to key `AnswerStarted(question_id)`, and M8 needs stream times. **Recommended:** extend it with `question_id: int`, `turn_id: int`, `t_start: float`, `t_end: float`, `lang: str` (all after the existing two fields, so positional construction `QuestionDetected(text, reason)` keeps working only if defaults are given — see 5.3). If the owner declines, M5 must ship an id via a wrapper type and the conflict is reported, not silently resolved.
- **O2 — Lexicon extras.** Section 7.2 lists words beyond the plan's lists (marked *extra*). Owner may strike them.

## 5. Existing implementation: what M5 builds on

Reuse, do not duplicate: `events.py` dataclasses, the EventBus, `config.py` (`DetectSettings`, `LLMSettings`, `STTSettings` — exact names **[VERIFY]**), the logging setup, and the STT pump/`tools/transcribe.py` wiring for WAV and live input. Do not edit STT, audio or VAD code.

## 6. Package structure and dependencies

```
src/copilot/
  detect/
    __init__.py          # public exports
    lexicon.py           # per-language data only (no logic)
    question.py          # classify(text, lang, mode) -> Classification | None   (pure)
    similarity.py        # normalize(), is_clearly_different()                   (pure)
    pipeline.py          # TurnAggregator: subscribes to TranscriptFinal, merges,
                         # flushes, classifies, publishes QuestionDetected
  llm/
    __init__.py
    context.py           # ConversationContext (provider-neutral)
tools/
  detect_questions.py    # developer tool (5.4)
tests/
  detect/
    test_question_table.py
    test_lexicon.py
    test_similarity.py
    test_pipeline.py
  llm/
    test_context.py
  test_detect_lazy_imports.py
```

No new third-party dependencies. Standard library only (`re`, `unicodedata`, `dataclasses`, `asyncio`, `collections`, `time`).

## 7. Contracts

### 7.1 Classifier (`detect/question.py`)

```python
@dataclass(frozen=True)
class Classification:
    reason: Literal["punctuation", "keyword", "all"]

def classify(text: str, lang: str, mode: str) -> Classification | None: ...
```

- Pure, synchronous, no I/O, no logging of text, no global mutable state.
- `lang` outside `pl|en|ru|uk` raises `ValueError` (config validation normally prevents this).
- Precedence when several rules match: `punctuation` > `keyword` > `all`. (`manual` is produced only by the aggregator.)
- In `questions` mode `all` is never returned. In `answer_all` mode a turn that matches neither rule but has ≥ `ANSWER_ALL_MIN_WORDS` words returns `all`.

**Normalization** (before matching): Unicode NFC; `casefold()`; collapse whitespace; treat `？` as `?`; strip leading/trailing quotes and brackets when checking the terminal character; keep diacritics (no folding). Matching is whole-word and Unicode-aware (no `\b` on ASCII-only assumptions; tests must cover Cyrillic and Polish letters such as `ł`, `ż`, `ї`, `є`, `ґ`).

**Sentence splitting:** split on `.`, `!`, `?`, `…` followed by whitespace or end of text, keeping the terminator. Abbreviation handling is out of scope; a mis-split can only produce an extra candidate sentence, and the rules below are tolerant of that.

**Rule 1 — punctuation:** any sentence terminated by `?` (including `?!`, `?"`, `?)`).

**Rule 2 — keyword,** evaluated per sentence:
1. *Initial words:* strip leading filler words (7.2), then if the first token is in the language's `INITIAL` set → match.
2. *Polar auxiliaries (English only):* `do/does/did/is/are` match only when the next token is in `AUX_FOLLOWERS` (e.g. `you, we, i, they, he, she, it, there, this, that, the, your, our, my, any, anyone`). This prevents "Do not forget…".
3. *Phrases:* any entry of the language's `PHRASES` list found as a whole-word sequence **anywhere** in the sentence → match.

**Rule 3 — answer_all:** see above.

Empty, whitespace-only or punctuation-only text returns `None`.

### 7.2 Lexicon (`detect/lexicon.py`)

Data only, so the owner can tune it without touching logic. Entries marked *extra* are beyond the plan's lists (open decision O2).

| Lang | `INITIAL` | `PHRASES` | Fillers |
|---|---|---|---|
| `pl` | czy, jak, dlaczego, co, kto, gdzie, kiedy, ile, jaki, jaka, jakie, który, która, które, *czemu, skąd, dokąd* | po co, proszę powiedzieć, może pan, może pani, *proszę opowiedzieć* | no, to, a, i, dobrze, więc, proszę, dobra |
| `en` | what, how, why, when, where, who, which, *whose* | can you, could you, would you, tell me, walk me through | so, and, but, ok, okay, well, now, right, alright |
| `ru` | что, как, почему, когда, где, кто, какой, какая, какое, какие, сколько, зачем, *куда, откуда, чей* | можете, расскажите, *скажите, объясните* | а, и, ну, так, хорошо, тогда, вот |
| `uk` | що, як, чому, коли, де, хто, який, яка, яке, які, скільки, навіщо, *куди, звідки* | можете, розкажіть, *скажіть, поясніть* | а, і, ну, так, добре, тоді, ось |

English polar auxiliaries `do, does, did, is, are` are handled by rule 2.2, not `INITIAL`. `can/could/would you` are phrases. `AUX_FOLLOWERS` is part of the lexicon.

### 7.3 Aggregator (`detect/pipeline.py`)

```python
class TurnAggregator:
    def __init__(self, bus, *, language, mode, merge_window_s,
                 context, clock=time.monotonic, scheduler=None): ...
    def start(self) -> None: ...          # subscribe to TranscriptFinal
    def close(self) -> None: ...          # flush pending, cancel timer, unsubscribe; idempotent
    def trigger_manual(self) -> bool: ... # True if a question was emitted
    def notify_answer_started(self, question_id: int) -> None: ...
    def notify_answer_done(self, question_id: int) -> None: ...
```

Constructor argument names for the bus and settings objects are **[VERIFY]** against the existing code; the shape above is the intent. `scheduler` is an injectable object with `call_later(delay_s, fn) -> handle` and `handle.cancel()`; the default wraps the running asyncio loop and is safe to call from other threads. `clock` is injectable so tests control time.

**State and behavior**

1. On `TranscriptFinal f`: ignore empty/punctuation-only text. If a turn is pending and `f` is mergeable, append; otherwise flush the pending turn and start a new one with `f`.
2. **Mergeable** means `0 ≤ f.t_start − pending.t_end ≤ merge_window_s` (stream time). A negative gap larger than a small tolerance (0.05 s) means the stream clock restarted — for example after an STT backend switch — so the pending turn is flushed and **not** merged. Whether M4 resets stream time on a switch is **[VERIFY]**; the rule is safe either way.
3. Merged text joins finals with a single space.
4. After each append: if the merged text's last non-quote/bracket character is `?` → **flush now** (D3). Otherwise (re)schedule a flush `merge_window_s` after the **arrival** of the last final (wall clock via `clock`).
5. **Flush:** assign `turn_id` (monotonic from 1), add the turn to `context`, classify (`classify(text, lang, mode)`), apply the gate (7.4), and publish `QuestionDetected` if it passes. Cancel any scheduled timer.
6. `close()` flushes a pending turn immediately (end of WAV file, application stop).
7. **Manual trigger:** emit `QuestionDetected(reason="manual")` for the pending turn if there is one (flushing it), otherwise for the most recent flushed turn. Returns `False` if there is nothing to answer. Manual triggers bypass the gate.
8. A `TranscriptFinal` that arrives after its turn was flushed by the timer is treated as a new turn, even if it was inside the window in stream time (inference latency can cause this). This is a documented limitation, not a bug.

All publishing happens on the asyncio loop thread (timer callbacks and handlers invoked there). If a final is delivered from another thread, the aggregator must marshal onto the loop thread; state is protected so that `trigger_manual()` may be called from any thread.

**Question text:** the merged turn text, normalized whitespace, capped at `MAX_QUESTION_CHARS = 1000` by trimming from the **start** (the end of a turn carries the question).

### 7.4 Gate: cooldown and "clearly different"

Implements the plan's cooldown without needing M6.

- State: `active_question_id` and its text, set by `notify_answer_started`, cleared by `notify_answer_done` (and by `close()`).
- If no answer is active → publish.
- If an answer is active and the candidate is **not** clearly different from the active question → suppress, log `suppressed=duplicate` (reason only).
- If clearly different → publish. M6 cancels the in-flight answer on every `QuestionDetected` it accepts.
- `is_clearly_different(a, b)` (`detect/similarity.py`): normalize both (casefold, strip punctuation, tokenize); duplicate if token-set Jaccard similarity ≥ `DUPLICATE_JACCARD = 0.6`, else different. Constant is named and tested at its boundary.
- The answer-state signal is supplied by method calls. In M6 the orchestrator wires `AnswerStarted/AnswerDone` events to these methods. M5 must not require those events to exist.

### 7.5 Context (`llm/context.py`)

```python
@dataclass(frozen=True)
class ContextTurn:
    turn_id: int
    speaker: Literal["THEM", "ME"]
    text: str
    t_start: float
    t_end: float

class ConversationContext:
    def __init__(self, max_turns: int, max_chars: int = 4000): ...
    def add_turn(self, speaker, text, t_start, t_end) -> ContextTurn: ...
    def history_before(self, turn_id: int, limit: int | None = None) -> tuple[ContextTurn, ...]: ...
    def render(self, turns) -> str: ...      # "THEM: …" lines
    def reset(self) -> None: ...
```

- Keeps at most `max_turns` (= `llm.context_turns`) **recent** turns **in addition to** the question's own turn: storage capacity is `max_turns + 1` so that `history_before(q.turn_id)` can still return `max_turns` earlier turns after the question's turn is stored.
- `history_before(turn_id, limit)` returns turns with `id < turn_id`, oldest first, at most `limit` (default `max_turns`), then trimmed from the oldest end until the rendered size is ≤ `max_chars`. A turn is never cut in half.
- Using `turn_id` rather than "latest" makes the result deterministic even if more speech arrived while M6 was busy.
- `render` produces `THEM: <text>` per turn, one per line. Mapping to Anthropic message objects is M6's job.
- In-memory only; `reset()` is called when the session stops. No text is logged, ever.

### 7.6 Events

| Event | When |
|---|---|
| `QuestionDetected(text, reason, …)` | one per accepted trigger, in turn order |
| `StatusChanged("detect", "ready", detail)` | `start()`; detail: mode, language, merge window |
| `StatusChanged("detect", "stopped", …)` | after `close()` |
| `ErrorEvent("detect", message, recoverable)` | classifier raised for a turn → `recoverable=True`, the turn is skipped and the session continues |

Field proposal for `QuestionDetected` (open decision O1): add `question_id: int`, `turn_id: int`, `t_start: float`, `t_end: float`, `lang: str`. Because Python dataclass defaults must trail non-default fields, either give all five defaults or make `QuestionDetected` keyword-constructed throughout. Document in `events.py` that times are stream time. `question_id` is unique per emission (manual re-triggers of the same turn get new ids); `turn_id` identifies the source turn for `history_before`.

## 8. Logging and latency

Log **durations and counts only**, never text:

- `final→flush` wait (merge delay), `final→QuestionDetected` total, per-reason counters, suppressed counters, manual triggers, dropped (non-question) turn counts at INFO on stop.
- Names of the plan's timestamps are respected: M5 contributes `t_final` (arrival of the last final in the turn) and `t_question_detected` to the M8 harness.

**Working target (unproven):** for turns ending in `?`, detection adds < 5 ms after the final; for other turns the added delay is ≤ `merge_window_s`. Report measured values; this is not an automated test beyond the immediate-flush behavior.

## 9. Developer tool

`tools/detect_questions.py`:

```
python tools/detect_questions.py --sentences .\local\detect\en.txt --language en
python tools/detect_questions.py --wav .\local\stt-samples\en.wav --language en
```

- Exactly one of `--sentences` or `--wav`.
- `--sentences`: one final per line; optional `start-end|` prefix in seconds (`12.0-14.2|Can you repeat that`); without a prefix the tool spaces lines 2.0 s apart. Runs with a fake clock, so it needs **no** audio, model or network.
- `--wav`: reuses the existing local-STT WAV path (as `tools/transcribe.py` does) and subscribes to the same EventBus; `--backend`/`--model` options follow that tool **[VERIFY]**.
- Options: `--config`, `--language`, `--mode {questions,answer_all}`, `--merge-window`.
- Output per detected question: `[t_start–t_end] (lang, reason, turn N) text`. With `--show-skipped`, non-question turns are listed as `-`. Text goes to the console only.
- Exit codes follow the other tools: Ctrl+C → 130; configuration or input errors → 2.

## 10. Testing

Automated tests need no hardware, network or models.

### 10.1 Sentence table (the plan's "done when")

`tests/detect/test_question_table.py` holds a table of `(lang, text, mode, expected_reason_or_None)`. Required minimum **per language: 12 positive, 8 negative, 4 edge cases**, covering every trigger rule and every `INITIAL`/`PHRASES` entry at least once. Starter rows (extend them):

| Lang | Text | Expected |
|---|---|---|
| en | `What is your pricing for the enterprise plan` | keyword |
| en | `So how long have you been working with Kubernetes` | keyword (filler skipped) |
| en | `Can you walk me through the architecture.` | keyword (phrase) |
| en | `Is that included in the price?` | punctuation |
| en | `Do not forget to send the file.` | None (aux guard) |
| en | `I know how it works.` | None |
| en | `That's what I wanted to say.` | None |
| pl | `Czy mogą Państwo przesłać ofertę` | keyword |
| pl | `Dobrze, a po co wam ta integracja` | keyword (phrase) |
| pl | `Proszę powiedzieć, jakie macie referencje.` | keyword (phrase) |
| pl | `Ile to kosztuje?` | punctuation |
| pl | `Wiem, jak to działa.` | None |
| pl | `Dziękuję bardzo za spotkanie.` | None |
| ru | `Расскажите о вашем опыте работы.` | keyword (phrase) |
| ru | `А почему вы выбрали этот вариант` | keyword (filler skipped) |
| ru | `Сколько стоит подписка` | keyword |
| ru | `Я знаю, как это работает.` | None |
| ru | `Спасибо за встречу.` | None |
| uk | `Скільки коштує ліцензія` | keyword |
| uk | `Розкажіть про ваш досвід.` | keyword (phrase) |
| uk | `Чому ви обрали цей підхід?` | punctuation |
| uk | `Я знаю, що це працює.` | None |
| uk | `Дякую, що приєдналися.` | None |

Edge cases to include: empty and punctuation-only input; `？` full-width; `?!`, `?"`; question word only mid-sentence; two sentences where only the second is a question; mixed case and extra spaces; `answer_all` mode with 3 vs 4 words (`all`); an English question sent with `lang="pl"` (not detected — D4); unknown `lang` raises.

**Known accepted false positives** (documented, kept in the table as `xfail(strict=True)` so a future change is noticed): Polish `Co do ceny, to…` ("as for the price…"), English `Who knows, maybe next week.` The rule set favors recall.

### 10.2 Other automated suites

| Area | Cases |
|---|---|
| Lexicon | every language has non-empty sets; no duplicates; entries already casefolded; no entry contains leading/trailing space |
| Similarity | boundary at `DUPLICATE_JACCARD`; punctuation/case insensitive; empty input |
| Aggregator | merge within window; no merge beyond window; negative gap (clock restart) not merged; `?` flushes immediately; non-`?` flushes only after the window (fake clock); reschedule on each final; `close()` flushes; idempotent `close()`; late final becomes a new turn; manual trigger with pending/without pending/with nothing; manual bypasses gate; timer cancelled on close |
| Gate | no active answer → publish; active + duplicate → suppressed; active + different → published; cleared by `notify_answer_done` |
| Modes | `questions` ignores plain statements; `answer_all` emits `all` for statements, keeps `punctuation`/`keyword` reasons when they apply |
| Order | `QuestionDetected` order equals turn order; `turn_id` and `question_id` strictly increasing |
| Context | capacity `max_turns + 1`; `history_before` excludes the question's own turn and later turns; `limit`; `max_chars` trimming drops oldest whole turns; `reset()`; `render` format |
| Errors | a classifier exception yields a recoverable `ErrorEvent` and the next turn still works |
| Privacy | `caplog` over a full run contains none of the test sentences |
| Regression | `tests/test_detect_lazy_imports.py` (no `faster_whisper`, `ctranslate2`, `webrtcvad`, `anthropic` imported by `copilot.detect` / `copilot.llm`); all existing tests green; `python -m copilot` still starts and exits |

Commands:

```
python -m pytest -q tests\detect
python -m pytest -q tests\llm
python -m pytest -q tests\test_detect_lazy_imports.py
python -m pytest -q
```

### 10.3 Manual Windows acceptance

Use permitted samples only, in the ignored `local/` directory; do not commit samples or transcripts. Record measured results and observations, not assumptions.

#### M5-TABLE — Sentence files per language
1. Create `local\detect\{pl,en,ru,uk}.txt` with 10–15 realistic lines each (mix of questions without `?`, statements, a split question).
2. Run `python tools\detect_questions.py --sentences .\local\detect\<lang>.txt --language <lang> --show-skipped`.
3. Check every line against your own expectation; note each miss and each false trigger.

**Pass:** exit code 0; obvious questions are detected; no obvious statement is detected in `questions` mode; deviations recorded.

#### M5-MERGE — Pause-split question
1. In a sentences file give two lines with a 1.0 s gap (`10.0-11.5|Tell me about` / `12.5-14.0|your experience with Python`).
2. Run the tool.

**Pass:** one question with `reason=keyword`, text joined. Repeat with a 3 s gap: two separate turns.

#### M5-WAV — Sample audio, four languages
1. Run `python tools\detect_questions.py --wav .\local\stt-samples\<lang>.wav --language <code>` (`ua.wav` uses `--language uk`) with the model already downloaded.
2. Compare detected questions with the questions in your private reference.

**Pass:** each spoken question in the sample triggers once, with a sensible reason; record misses.

#### M5-MANUAL — Manual trigger
Using the tool's interactive option or a small Python snippet, call `trigger_manual()` after a non-question statement.

**Pass:** one `manual` question for that statement; calling it with no speech yet returns `False`.

#### M5-LIVE — Live smoke test (optional until M7)
Run the tool with `--live`-equivalent wiring from `tools/transcribe.py` if it is exposed, with a permitted call/video.

**Pass:** questions appear shortly after they are spoken; no exceptions; Ctrl+C exits with 130.

#### M5-PRIVACY
Run any acceptance case, then search `%LOCALAPPDATA%\MeetingCopilot\logs\meeting-copilot.log` for a distinctive phrase from the input. Run `git ls-files local recordings`.

**Pass:** the phrase is absent from the log; nothing under `local/` or `recordings/` is tracked.

## 11. Increments

Implement one at a time. Each ends with passing tests and a review. Wait for approval between increments.

| Increment | Implement | Accepted when |
|---|---|---|
| **5.0 Verify & reconcile** (blocking) | Read the unread sources listed in section 0; produce a short report: actual event definitions, EventBus API, config models, stream-time behavior after backend switch, STT pump API, existing test conventions; list every **[VERIFY]** item resolved or in conflict with this spec; ask the owner O1/O2 | report delivered; owner answers; no code changed |
| 5.1 Classifier | `lexicon.py`, `question.py`, `similarity.py`, sentence table, lexicon and similarity tests | table tests pass for all four languages |
| 5.2 Context | `llm/__init__.py`, `llm/context.py`, context tests | context tests pass; no `anthropic` import |
| 5.3 Aggregator | `pipeline.py`, `QuestionDetected` fields (per O1), `events.py` docs, config use | aggregator, gate, mode and order tests pass with fake clock and scheduler |
| 5.4 Tool and wiring | `tools/detect_questions.py`, startup unchanged, lazy-import test | M5-TABLE, M5-MERGE and M5-MANUAL pass |
| 5.5 Handover | README M5 section and corrected intro, `config.toml` comments if needed, acceptance run on all four languages | M5-WAV and M5-PRIVACY recorded; Definition of Done complete |

## 12. Definition of Done

- [ ] Increment 5.0 report accepted; open decisions O1/O2 answered.
- [ ] Sentence-table unit tests pass for `pl`, `en`, `ru`, `uk` (plan's M5 criterion).
- [ ] Sample WAVs produce the expected question triggers (plan's M5 criterion), results recorded per language.
- [ ] Merge window, immediate `?` flush, gate, manual trigger and `answer_all` behave as specified.
- [ ] Context returns the previous `llm.context_turns` turns for a given question deterministically.
- [ ] No transcript text in logs; no new third-party dependency; no new config keys.
- [ ] `python -m copilot` still starts and exits; lazy-import test passes; all earlier tests still pass.
- [ ] README describes M5 and corrects the stale intro; this spec is committed at `doc/spec/M5-question-detection.md`.
- [ ] No models, transcripts, recordings or local samples tracked by Git.

## 13. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Keyword heuristics miss questions or fire on statements | Recall-biased rules, data-driven lexicon, sentence table kept as the regression suite, manual trigger as a safety net |
| Merge window adds latency | Immediate flush for turns ending in `?`; only non-`?` turns wait |
| Late finals split one question in two | Documented limitation (7.3 item 8); the gate prevents a duplicate answer while one is streaming |
| Stream clock reset after STT backend switch | Negative-gap rule (7.3 item 2) |
| Whisper omits `?` | Keyword rule covers it |
| Mixed-language speaker | Out of scope (D4); the language dropdown/hotkey is M7 |
| Context grows too large for the LLM | `max_turns` and `max_chars` bounds |
| Transcript privacy | In-memory only, never logged, cleared on stop |

## 14. Instructions for GitHub Copilot Agent

1. Read the plan, the M0, M1, M3 and M4 specs, this document and the current code. Do not infer unread content.
2. Check Git status and run the existing tests before changing anything. Preserve unrelated changes.
3. Present the **Increment 5.0 report only**, ask the owner open decisions O1 and O2, and stop.
4. After approval, implement one increment at a time. For each: report files changed, commands run, test results, checks not performed, and deviations.
5. Verify actual names (EventBus methods, settings classes, `TranscriptFinal` fields) against the code; do not trust the placeholders marked **[VERIFY]**.
6. Do not change fields of existing events, STT, audio or VAD behavior.
7. Do not claim Windows, real-audio or real-model verification that was not performed.
8. If this document conflicts with the plan or with the code, report the conflict and ask.
