# M7a — Reliable Question Detection: Manual Ask by Mouse (and Hotkeys)

**Product:** Meeting Copilot
**Milestone:** M7a — first slice of M7 (UI overlay), focused on question detection fallback
**Source of truth:** `doc/meeting-copilot-plan.md` (sections 2, 4.4, 4.5, 4.6, 7, 8, 10)
**Foundation:** M0–M6 implementation, commit `ed19ea0` ("Detect unpunctuated questions: lexicon fixes, smart LLM gate, manual ask APIs"), `doc/spec/M5-question-detection.md`, `doc/spec/M6-llm-answers.md`
**Target:** Windows 10 x64, Python 3.11
**Commit as:** `doc/spec/M7a-manual-ask-and-hotkeys.md`
**Status:** Revision 2 (mouse-first). Ready for implementation. Items marked **(owner decision)** can be changed before coding starts.

**Revision 2 change:** the owner's top priority is that **everything can be done with the mouse, without looking at the keyboard**. The UI section was redesigned around that. Hotkeys stay, but they are only shortcuts for actions that already have a button, gesture or menu entry.

---

## 0. Inspection basis

| Source | Status |
|---|---|
| Repo `meeting-copilot`, HEAD `ed19ea0` | Read: `detect/question.py`, `detect/lexicon.py`, `detect/pipeline.py`, `events.py`, `llm/service.py`, `llm/context.py`, `config.py`, `config.toml`, `README.md`, tests list, `tools/answer.py` (wiring only) |
| Tests | **Not run** in this inspection. Run `python -m pytest -q` before starting |
| Windows, Qt, global hotkeys | Not verified. Everything UI-related is new |
| Deepgram / Claude live calls | Not made |

## 1. Problem

Deepgram sometimes returns a Ukrainian question **without `?`** (English usually has it; local Whisper adds it). Detection that depends on punctuation is unstable. Pure word lists cannot be 100% either, because many questions are only intonation ("Ви працюєте з Python").

**Goal:** a question is answered automatically in almost all cases. When it is not, the user sends it manually with **one or two mouse clicks**, without touching the keyboard and without leaving the meeting window.

## 2. Strategy (three layers)

| Layer | What it does | Cost / latency | Status in repo |
|---|---|---|---|
| 1. Lexicon | Fast rules: `?`, wh-words, `чи / ли / czy` as clause-initial or particle, imperative phrases | none | **Implemented** (`detect/lexicon.py`, `detect/question.py`) |
| 2. LLM gate (`detect.mode = "smart"`) | Unclear turns go to Claude with a `<skip>` instruction; `<skip>` is never shown | one short Haiku call per unclear turn; no extra latency for a real question | **Implemented** (`reason="llm_gate"`, `AnswerSkipped`) |
| 3. Manual ask | On-screen buttons, per-row buttons, mouse selection, context menu, input box; hotkeys as shortcuts | none | **Backend implemented** (`trigger_manual`, `ask_turns`, `ask_text`, `recent_turns`). **UI and hotkeys missing → this spec** |

No layer is 100% alone. Together: automatic catches most, manual catches the rest in about one second.

## 3. Findings that affect M7a

1. **No `ui/` package and no hotkey module exist.** README says hotkey wiring is planned for M7. Only a console tool (`tools/answer.py --manual`) uses the manual APIs.
2. **Manual API return value is misleading across threads.** `_call_on_loop` returns `True` when the call was *scheduled* from another thread, not when something was answered. The UI cannot tell "nothing to answer" from success. → new `ManualAskRejected` event (5.1).
3. **`AnswerSkipped` has no consumer.** The UI must use it to mark a turn as not answered and make **Ask** prominent.
4. **`ask_text` can duplicate text in the prompt.** It adds a *new* THEM turn, while `history_before(turn_id)` returns all older turns. If the user selects part of an existing line, that line is in the history and the selection is also the question. → selection asks must exclude the source turns (5.3).
5. **Turn list for the UI has no event.** `on_turn` is a callback, not an event. The UI (and a future WebSocket bridge) need `TurnCommitted` (5.2).
6. **Manual always supersedes the active answer** (`reason="manual"` bypasses duplicate suppression). The UI shows only the latest answer; an earlier HEARD line can be asked again when needed.
7. **Misses are only counted** (`dropped`), not recorded (section 8).

## 4. Decisions

| # | Decision | Value |
|---|---|---|
| D1 | One Qt-free `ManualAskController` is the **only** entry point for buttons, menus, gestures and hotkeys | yes |
| D2 | **Mouse first.** Every manual action has a visible mouse path. No action needs Shift, Ctrl or any key | yes |
| D3 | Only **buttons** send. Clicking a row's text never sends (it only starts text selection) | yes |
| D4 | Manual ask never uses the `<skip>` gate and always answers | yes (already true for `reason="manual"`) |
| D5 | No confirmation dialogs for manual ask. Accidental replacement is fixed by "Previous answer" (6.9) | yes |
| D6 | The overlay **never takes keyboard focus from Zoom/Meet**, except while the input box is open | yes, verify on Windows 10 |
| D7 | Default hotkeys use `Ctrl+Alt+…`. Tooltips on every button show the matching hotkey | yes **(owner decision)** |
| D8 | Hotkey library behind a small `HotkeyBackend` interface (`keyboard` or `pynput`, plan §4.6) | pick at implementation, verify on Windows 10 |
| D9 | Miss recording is **off by default** and respects the transcript-privacy setting | yes |
| D10 | Manual ask uses the language from the UI language dropdown | yes |

## 5. Backend changes (small, no change to layers 1–2)

### 5.1 `ManualAskRejected` event
Add to `events.py`:

```python
@dataclass(frozen=True, slots=True)
class ManualAskRejected:
    reason: Literal["no_turn", "no_them_turn", "empty_text", "not_running"]
```

Publish from `TurnAggregator` when a manual call cannot produce a question: no turn exists yet, selected turns have no `THEM` turn, text has no words, aggregator not started/closed. The `bool` return values stay for tools and tests; the UI relies on the event.

### 5.2 `TurnCommitted` event
Add to `events.py`:

```python
@dataclass(frozen=True, slots=True)
class TurnCommitted:
    turn_id: int
    text: str
    lang: str
    t_start: float
    t_end: float
    outcome: Literal["question", "unclear", "dropped", "manual"]
```

- Publish from `TurnAggregator._report_turn` (same place `on_turn` is called). Keep `on_turn` working.
- `outcome`: `question` = layer 1 matched; `unclear` = sent to the LLM gate (`smart` mode); `dropped` = no trigger; `manual` = created by a manual action.
- Final row state comes from later events: `AnswerStarted` → answered, `AnswerSkipped(turn_id)` → not a question, `AnswerAborted` → aborted. The UI maps `question_id → turn_id` from `QuestionDetected` (it carries `turn_id`).

### 5.3 Selection ask without duplicates
Extend `TurnAggregator.ask_text(text, lang=None, source_turn_ids=())`.

When `source_turn_ids` is given, the prompt history must **not** contain those turns. Mechanism is the implementer's choice (for example a history cutoff stored on the question). Test: selection from turn 7 → prompt has turns before 7, then the selected text once, and turn 7's full text zero times.

### 5.4 `ManualAskController` (new, Qt-free) and the action registry
Location: `src/copilot/manual.py`.

```python
class ManualAskController:
    def ask_last(self, n: int) -> None                       # Ask last / Last 2 / Last 3
    def ask_turns(self, turn_ids: Sequence[int]) -> None     # row Ask, "with previous"
    def ask_selection(self, text: str, source_turn_ids: Sequence[int], lang: str) -> None
    def ask_text(self, text: str, lang: str) -> None         # input box
    def cancel(self) -> None
    def regenerate(self, style="same") -> None
```

Rules:
- Thread-safe: callable from the Qt main thread and from the hotkey thread.
- No return value for the UI; outcomes arrive as events.
- **Action registry** `MANUAL_ACTIONS`: one entry per action with `id`, `label`, `mouse_entry` (button / row button / context menu / selection popup), `hotkey_key` (config name or `None`). A test fails if any action has no `mouse_entry` (guards decision D2).

### 5.5 Config additions

```toml
[detect]
mode = "smart"
manual_last_turns = 2          # exists; used by the ask_last hotkey
retain_turns = 20              # exists
record_misses = false          # new, see section 8

[hotkeys]                      # new, all optional shortcuts
ask_last_one = "ctrl+alt+q"    # Ask last (1 line)
ask_last = "ctrl+alt+a"        # last N lines (detect.manual_last_turns)
ask_selected = "ctrl+alt+s"    # current mouse selection
open_input = "ctrl+alt+t"      # Type… box
cancel = "ctrl+alt+x"          # Stop
regenerate = "ctrl+alt+r"
```

Validate in `config.py` (pydantic, `extra="forbid"`): known names, parsable combos, no duplicates. Invalid → `ConfigError` naming the key.

## 6. UI specification (PySide6 overlay) — mouse first

### 6.1 Principles
1. Every way of sending is a **visible, labelled** button, gesture or menu item. Hotkeys are shortcuts to the same actions, never the only way.
2. **No modifier keys** are needed for anything.
3. Common cases take **one click**. No case takes more than **two**.
4. Labels are plain words ("Ask", "Ask last", "Stop"), not icons alone.
5. Big targets: buttons and rows at least **36 px high**; fonts follow `ui.font_size`.
6. The same action always looks and sits the same: orange **Ask**.
7. Things must not move under the cursor while the user is aiming (6.7).

### 6.2 Layout

```
┌ ● Listening  [Deepgram]  [Mode ▾]  [uk ▾] ─────────────────┐
│                                         [ Clear ] [ Notes ] [Settings] │
│ HEARD                                                       │
│ ▍ 12:01  Розкажіть про ваш досвід        Q       [ Ask ] ✎ │
│ ▍ 12:02  Ви працюєте з Python     not answered   [ Ask ] ✎ │  ← orange bar, filled button
│ ▍ 12:02  А скільки це коштує             Q       [ Ask ] ✎ │
│                                         [ ↓ 2 new ]         │
│ [ Ask last ] [ Last 2 ] [ Last 3 ] [ Type… ] [ Stop ]      │
│ ANSWER   asked: "Ви працюєте з Python"  [manual]             │
│  • …streaming answer…                                       │
└─────────────────────────────────────────────────────────────┘
```

### 6.3 All the ways to send, by mouse

| # | Situation | Mouse action | Result | Hotkey |
|---|---|---|---|---|
| 1 | They just asked something | Click **Ask last** | last line | `ask_last_one` |
| 2 | Question was split by a pause | Click **Last 2** or **Last 3** | last 2 or 3 lines joined | `ask_last` (N = `manual_last_turns`) |
| 3 | A question higher in the list | Click **Ask** on that row | that line | — |
| 4 | Line plus the one before | Right-click the row → **Ask with previous line** (or "…2 previous lines") | joined lines | — |
| 5 | Part of a line, or several lines | **Drag** over the text, release → floating **Ask ▶** appears at the selection → click it | exactly the selected text | `ask_selected` |
| 6 | Recognition error, or your own wording | Click **✎** on a row, or **Type…** → edit → **Send** | edited text | `open_input` |
| 7 | Paste a question from elsewhere | **Type…** → **Paste** → **Send** | pasted text | `open_input` |
| 8 | Ask the same line again | Click **Ask** on an already answered row | same line again | — |
| 9 | Stop the answer | Click **Stop** | answer cancelled | `cancel` |

### 6.4 Row states

| State | Source | Visual | **Ask** button |
|---|---|---|---|
| Listening (partial) | `TranscriptPartial` | grey italic, no bar | hidden |
| Answered (auto) | `QuestionDetected` `punctuation/keyword/all` + `AnswerStarted` | green bar, chip `Q` | outlined (quiet) |
| Answered (AI-checked) | `llm_gate` + `AnswerStarted` | green bar, chip `Q·AI` | outlined |
| **Not answered** | `AnswerSkipped` or `outcome="dropped"` | **orange bar**, text "not answered" | **filled orange** (stands out) |
| Answered (manual) | `reason="manual"` | blue bar, chip `Q·M` | outlined |

Keep the last `detect.retain_turns` rows (default 20).

### 6.5 Selection popup (drag to select)
- Works across one or several rows; whole rows or part of a row.
- On mouse release over a non-empty selection, a small **Ask ▶** button appears next to the end of the selection.
- Click **Ask ▶** → `controller.ask_selection(selected_text, source_turn_ids, lang)`.
- Popup disappears when the selection is cleared (click elsewhere, scroll away). It never takes focus.
- Selection is stored by `turn_id`, so new rows arriving do not clear or shift it.

### 6.6 Right-click menu on a row
**Ask this line** · **Ask with previous line** · **Ask with previous 2 lines** · **Edit and ask…** · **Copy text**.

### 6.7 List behavior (no mis-clicks)
- Newest row at the bottom; the list auto-scrolls.
- **While the mouse is over the list, auto-scroll pauses** so rows do not jump under the cursor. New rows show as a pill **↓ N new**; clicking it scrolls to the latest.
- Same pause if the user scrolled up to read.
- Rows keep a fixed height; chips and buttons never change position when state changes.

### 6.8 Input box (type, paste, fix text)
- Inline under the HEARD pane, hidden by default; opened by **Type…**, **✎**, "Edit and ask…" or `open_input`.
- Prefilled with the selected text, or the row text, or the last turn, so the user only fixes mistakes.
- Buttons: **Send**, **Paste**, **Clear**, **Cancel**. Language dropdown defaults to the current STT language.
- `Ctrl+Enter` = Send and `Esc` = Cancel are extras only.
- While it is open, the overlay may take keyboard focus (needed for typing); when closed it returns to no-focus mode (D6).

### 6.9 Feedback and safety
- `AnswerSkipped` → row turns orange with **Ask** filled. No popup, no sound.
- `ManualAskRejected` → toast for about 2 s: "Nothing to answer yet" / "Select some of their speech".
- Manual ask replaces a streaming answer without a dialog. The ANSWER header shows only the latest asked question and its reason (`auto`, `AI-checked`, `manual`).
- Earlier questions remain available in HEARD. Asking an earlier row or selected transcript text requests a fresh answer; the UI does not keep a separate answer-navigation history.
- **Clear** asks for confirmation, then clears transcript rows, the current question and answer, conversation history, session notes, selections, and any in-progress answer. Listening continues. Opted-in miss records already written to disk are not deleted.
- Hotkey registration failure → `StatusChanged("hotkeys", "error", detail)` and a one-line banner naming the key.

### 6.10 Window behavior (does not disturb the call)
- Frameless, always-on-top, **no-activate**: clicking buttons must not move keyboard focus away from Zoom/Meet (Qt `WindowDoesNotAcceptFocus` and/or `WS_EX_NOACTIVATE`; verify on Windows 10 with Zoom and with Meet in Chrome).
- Every button tooltip shows its hotkey, for example "Ask last (Ctrl+Alt+Q)". A small **?** in the header lists all hotkeys.
- If the overlay is narrow, the footer buttons wrap to two lines instead of shrinking below 36 px height.

## 7. Hotkeys

- `HotkeyBackend`: `register(combo, callback)`, `unregister_all()`, reports conflicts.
- Callbacks run in the library's thread and **must not touch Qt objects**. They call `ManualAskController` only; the UI reacts to bus events.
- `ask_selected` needs the overlay's current selection (Qt thread). The overlay publishes selection changes to a thread-safe `SelectionState` holder that the hotkey callback reads.
- Low-level hooks can trigger antivirus warnings (plan §10): README note, swappable backend.
- Unregister on exit; never log typed keys, only combo names.

## 8. Miss recording (improves layer 1 over time)

A **miss** is a turn that auto-detection did not answer, followed within ~15 s by a manual ask that includes it.

- `MissRecorder` subscribes to `TurnCommitted`, `AnswerSkipped`, `QuestionDetected(reason="manual")`.
- When `detect.record_misses = true` and transcript logging is allowed (plan §4.7), append JSONL: `{lang, text, auto_outcome, manual_ask}`.
- Default **off**, because it stores transcript text.
- `tools/misses_to_cases.py` prints candidate rows in the format of `tests/detect/test_question_table.py` for the developer to review.
- Full session log and p50/p95 remain M8.

## 9. Verification of layers 1 and 2 (already implemented)

Before building UI, confirm the baseline. These are **expected** results; run them and fix the table or lexicon if reality differs.

| Text (uk, no `?`) | Expected |
|---|---|
| Чи є у вас досвід з Python | `keyword` |
| Скажіть, чи є знижка | `keyword` |
| Розкажіть про ваш досвід | `keyword` |
| Ви працюєте з Python | no rule match → `llm_gate` in `smart` mode |
| Дякую, що приєдналися | not a question (`dropped`, or gate returns `<skip>`) |

Also run the same sentences through Deepgram (live or `tools/replay.py`) to see the real text it produces.

## 10. Tests

**Unit (no Qt, no network)**
- `ManualAskController` with fake aggregator/service: each method calls the right API once.
- **Action registry:** every action in `MANUAL_ACTIONS` has a `mouse_entry` (no action is keyboard-only).
- `ManualAskRejected` for: no turns yet, selection without THEM turns, empty text, aggregator closed.
- `TurnCommitted` outcomes for `question / unclear / dropped / manual`.
- Selection ask: source turns excluded from prompt history, selected text present exactly once.
- Hotkey config parsing, duplicate detection, conflict handling with a fake `HotkeyBackend`.
- `TurnListModel` (Qt-free view-model): `unclear → skipped → manual answered`; only the latest question and answer are displayed; selection stored by `turn_id` survives new rows; auto-scroll pauses while hovered.
- Menu and button definitions map to the expected controller calls (Last 2 → `ask_last(2)`, "with previous 2 lines" → `ask_turns` of 3 ids, and so on).

**UI (Qt offscreen, if `pytest-qt` is added; otherwise only the view-model)**
- Click **Ask** on a row; drag-select shows **Ask ▶**; right-click menu items present; **Ask** turns orange after `AnswerSkipped`.

**Manual on Windows 10 (mouse only, keyboard untouched)**
1. Play a Ukrainian recording with questions with and without `?`.
2. Unanswered lines are orange; click **Ask** → answer streams.
3. Click **Last 2** for a question split by a pause.
4. Drag over part of a line → **Ask ▶** → only that text is answered, the source line is not duplicated in the prompt (check the debug log).
5. Right-click a row → **Ask with previous line**.
6. **✎** → fix a word → **Send**.
7. Click **Ask** on an earlier HEARD row during streaming → its answer replaces the current answer. Selecting earlier transcript text and clicking **Ask ▶** also requests a fresh answer.
8. While the list is filling, move the mouse over it → rows stop jumping; **↓ N new** appears.
9. Click overlay buttons while Zoom is focused → Zoom keeps keyboard focus.
10. Repeat the key actions with the hotkeys; same results.

## 11. Acceptance criteria

1. Every manual way in 6.3 works **with the mouse only**; the action-registry test passes.
2. A missed Ukrainian question can be sent in **one click** (row **Ask**, or **Ask last**), and in at most two clicks in every other case.
3. `<skip>` text never appears on screen; skipped turns are orange with a filled **Ask**.
4. Buttons, menus, gestures and hotkeys all go through `ManualAskController` (no duplicated logic).
5. Manual ask never blocks the UI and never opens a confirmation dialog; an earlier question can be asked again from HEARD.
6. A failed manual ask always gives visible feedback.
7. Clicking the overlay does not take keyboard focus from Zoom/Meet (except while the input box is open).
8. `python -m pytest -q` passes; new tests cover sections 5 and 10.
9. With `record_misses = false`, M7a writes no transcript text.
10. Confirmed **Clear** removes current in-memory session content and notes, cancels an active answer, and keeps listening.

## 12. Risks

| Risk | Mitigation |
|---|---|
| Overlay steals focus and disturbs the call | No-activate window (D6), manual test 9, input box is the only exception |
| Accidental click replaces a good answer | Keep the latest answer only; ask the earlier HEARD row again if needed |
| Accidental session clear | Show a confirmation dialog with **No** as the default choice |
| Rows jump while aiming | Hover/scroll pause, fixed row heights, **↓ N new** pill |
| Global hotkeys flagged by antivirus or clashing with Zoom/Meet | Configurable combos, swappable backend, README note |
| Gate cost grows on chatty calls | Count `llm_gate` calls and `<skip>` rate in the detection summary log; raise gating word minimum if needed |
| Gate wrongly skips a real question | Row stays visible, orange, with **Ask**; misses recorded when enabled |
| Wrong language selected makes rules fail | Visible language dropdown; manual ask uses it (D10) |
| Hotkey thread touches Qt by mistake | Controller-only rule (section 7) and a test that callbacks never import Qt |

## 13. Out of scope for M7a

System tray, full settings dialog, pause, opacity/font controls, WebSocket bridge (the new events are plain dataclasses, so it can forward them later), Silero VAD, session JSONL log (M8), `ME:` turns.

## 14. Implementation order

1. Run baseline tests and the section 9 Ukrainian table.
2. `events.py`: `ManualAskRejected`, `TurnCommitted`; publish them in `TurnAggregator` (+ tests).
3. `ask_text(..., source_turn_ids)` duplicate fix (+ test).
4. `manual.py` controller, `MANUAL_ACTIONS` registry and registry test.
5. `TurnListModel` view-model (Qt-free) with hover-pause, stable selection, and latest-question-only state (+ tests).
6. PySide6 overlay: HEARD rows with **Ask** and **✎**, footer buttons, **Ask ▶** selection popup, right-click menu, input box, toast, latest-answer display, no-activate window.
7. `[hotkeys]` config + `HotkeyBackend` + tests with a fake backend; wire to the controller; tooltips with hotkeys.
8. Windows 10 manual checklist (section 10).
9. Optional: `MissRecorder` and `tools/misses_to_cases.py`.
10. README section: buttons, gestures, hotkeys, privacy note for miss recording.
