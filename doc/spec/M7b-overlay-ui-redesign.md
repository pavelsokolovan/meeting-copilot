# M7b — Overlay UI/UX Redesign

**Product:** Meeting Copilot
**Milestone:** M7b
**Foundation:** M7, M7a, repo commit `fe40e70`
**Target:** Windows 10 x64, Python 3.11, PySide6
**Commit as:** `doc/spec/M7b-overlay-ui-redesign.md`
**Mockup:** https://claude.ai/artifact/HFMEPmJacsPyxur88RSzY5 (if it differs from this text, this spec wins)
**Status:** Draft for owner review. Check **(owner decision)** items before coding.

---

## 0. Inspection basis

Read: `ui/overlay.py`, `ui/styles.py`, `ui/viewmodel.py`, `ui/tray.py`, `user_settings.py`, `tests/ui/test_overlay_manual.py`, M7a spec. Tests and the app were **not run**. Windows behavior is not verified; see **[VERIFY]**.

## 1. Problem

- About 18 controls plus two per transcript line, all with similar weight.
- Two different buttons are called **Stop** (listening and answer).
- "not answered" with orange fill on most rows hides what matters.
- Transcript and answer have equal height, but the transcript holds many lines and the answer only one.
- Green "Listening" is shown together with a "No system audio" warning.

**Goal:** a calm, modern overlay where the user sees at a glance what is happening, with more transcript and one clear main action.

## 2. Scope

**In:** layout, styling, ☰ menu, transcript rows, answer card, footer, visual states, splitter.
**Out:** audio, STT, detection, LLM, events, hotkeys, tray menu, settings and notes dialog contents, light theme.

## 3. Decisions

| # | Decision |
|---|---|
| D1 | Secondary controls move to a ☰ menu |
| D2 | Transcript takes most free height. Answer starts at 280 px, is resizable, and grows with the window |
| D3 | "Stop" means only **stop listening** (`■ Stop`). The answer button is **Stop answer** |
| D4 | Ask appears only on the hovered or selected-text row. The edit pencil is temporarily omitted; right-click still offers edit and ask. One click still asks (keeps M7a) |
| D5 | Only buttons send; clicking row text never sends (M7a D3) |
| D6 | Unanswered rows are neutral. This replaces the orange style in M7a 6.4 **(owner decision)** |
| D7 | Text selection works inside one line only. For several lines use **2**, **3** or the right-click menu. This changes M7a 6.5 **(owner decision)** |
| D8 | The overlay still never takes focus, except while the input box is open |

## 4. Layout (top to bottom)

```
● Listening ▮▮▮                    [UK ▾] [☰] [×]
Meeting copilot · Deepgram        Point at a line to ask it
[banner, only when needed]
 12:01  Сьогодні ми поговоримо…
 12:02  Хто був автором Кобзаря?        [Ask]
 live partial text…                        [↓ 2 new]
═══════════ splitter ═══════════
┌ question                              [manual] ┐
│ answer (scrolls)                               │
│ Shorter  Longer  Retry                    Copy │
└────────────────────────────────────────────────┘
[ Ask last line | 2 | 3 ]  [Type…]  [Pause]  [■ Stop]
```

- Default window 440×700, minimum 360×520. Saved geometry is kept.
- Below 420 px wide the footer wraps to two rows.
- The header stays the drag area. The resize grip stays.

### 4.1 ☰ menu (`QMenu`)

| Item | Action |
|---|---|
| Mode ▸ | Checkable list; readable names (`meeting_copilot` → "Meeting copilot"). Config values unchanged |
| Speech engine ▸ | Deepgram / Local, current one checked; enabled only while listening or paused. Note: "Deepgram sends audio to the cloud" |
| Session notes… | `_show_notes` |
| Settings… | `_show_settings` |
| Keyboard shortcuts | `_show_hotkey_help` |
| Clear session… | `_confirm_clear_session`, default **No** |
| Quit | `on_quit` |

**[VERIFY]** the menu and submenus open and close correctly on a no-focus window, and do not take focus from Zoom/Meet.

### 4.2 Transcript

- Replace `QTextBrowser` with `QListWidget` and a `TurnRowWidget`.
- Row: time (from `TurnCommitted.t_start` if it can be shown as clock time, else turn number), wrapped text, reserved space for Ask so nothing moves on hover.
- Update rows by `turn_id`; do not rebuild the whole list on each event.
- Keep: right-click menu, hover/scroll pause, **↓ N new**, live partial.
- Selecting text in a row shows **Ask selection**.
- **[VERIFY]** mouse selection in `QLabel` (`TextSelectableByMouse`) on a no-focus window. Do this first; if it fails, stop and ask the owner.

| Row status | Visual |
|---|---|
| `not_answered` | plain, muted text, no label |
| `question`, `unclear` | normal text |
| `answering` | blue tint, "answering…" |
| `answered` | small ✓ |
| `aborted` / `superseded` | muted "stopped" / "replaced" |
| hovered | lighter background, Ask visible |

### 4.3 Answer card

- Header: asked question (two lines maximum, full text in tooltip) and reason.
- Body: read-only, scrolls, follows streaming text.
- Actions: Shorter, Longer, Retry, Copy. While `answer_active`, **Stop answer** replaces Retry, and Shorter/Longer are disabled.
- Timing line moves to the card tooltip.
- Empty state: "Answers appear here. Point at a line and press Ask."

### 4.4 Splitter

Vertical `QSplitter` between transcript and answer. Extra window height goes to the transcript. Minimum heights: transcript 160 px, answer 120 px.

Save the answer height in `ui-settings.json` as `"layout": {"answer_height": 280}`. Add `layout` to `UserSettingsStore._validate_data` and `_save`; `window` validation stays strict. Note: an older build will treat the new file as corrupt and use defaults.

The input box (**Type…**) opens above the footer and takes its space from the transcript.

## 5. Visual states

| State | Dot and title | Banner | Footer |
|---|---|---|---|
| Idle | grey "Ready" | — | one large **Start listening**, plus Type… |
| Starting / stopping | amber | — | disabled |
| Listening | green | — | full |
| No audio (`no_audio_warning`) | amber "No sound" | "Check the call's output device." | full |
| Paused | amber "Paused" | — | **Resume** instead of Pause |
| Answering | green "Answering…" | — | full |
| Local fallback | green | "Using local STT — higher latency" | full |
| Error | red "Error" | error text | **Start listening** |
| LLM disabled | green "Transcription only" | reason | Ask buttons disabled |

Keep the consent tooltip on Start and the demo-mode banner.

## 6. Style

Put all colors and styles in `styles.py`; no inline color strings in widgets.

| Token | Value |
|---|---|
| window | `#181d25` |
| surface (answer, hover) | `#222935` |
| button | `#262d38` |
| text / muted | `#e8edf2` / `#aeb9c7` |
| primary | `#7cb7ff` with text `#0f1723` |
| ok / warning / danger | `#5fd9a2` / `#edc45c` / `#ff9b9b` |

- Font: Segoe UI. `ui.font_size` applies to transcript and answer only; controls use a fixed size.
- Buttons at least 36 px high, radius 8 px. Only **Ask last line** and row **Ask** use the primary color.
- Icon-only buttons (☰, ×) have a tooltip and accessible name. Hotkey tooltips stay.

## 7. Implementation order

Each step must leave the app working and tests green.

1. Run `python -m pytest -q` and record the baseline. Do the selection **[VERIFY]** spike (4.2).
2. ☰ menu; remove Clear, Notes, Settings, mode and STT buttons from the header.
3. New footer, answer card, **Stop answer**.
4. Splitter and saved height.
5. Row widgets replace `QTextBrowser`.
6. Visual states and styles.
7. Update `tools/ui_demo.py` to show every state, and the README.

Move new widgets into separate files (`ui/transcript.py`, `ui/answer_card.py`, `ui/footer.py`); `overlay.py` is already about 1,100 lines.

`ManualAskController` stays the only path for manual asks. The view-model changes only if a state above cannot be derived from it.

## 8. Tests

`test_overlay_manual.py` depends on `QTextBrowser`, anchor links, cross-line selection and equal button heights. Rewrite those parts and keep the behavior checks.

Add tests (offscreen Qt):
- every ☰ item calls its handler;
- row Ask calls the same controller method as before;
- **Stop answer** shows only while answering and calls `cancel`;
- each state in section 5 gives the expected title, banner and buttons;
- answer height is saved, restored, and an invalid value is rejected;
- row updates keep the selection and scroll position.

## 9. Acceptance on Windows 10

1. During a Zoom or Meet call, clicks on rows, buttons and the menu leave keyboard focus in the call.
2. A missed question can be asked in one click.
3. At 440×700 the transcript is clearly taller than the answer and shows at least 8 one-line rows.
4. Only one control on screen is called "Stop".
5. No system audio shows amber, never green "Listening".
6. At 360 px width and font size 20, nothing is clipped.
7. Splitter position survives a restart.
