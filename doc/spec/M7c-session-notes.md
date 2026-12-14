# M7c — Session Notes: Start Card, Shared Editor and Settings

**Product:** Meeting Copilot
**Milestone:** M7c
**Foundation:** M7b, repo commit `f239e05`
**Target:** Windows 10 x64, Python 3.11, PySide6
**Commit as:** `doc/spec/M7c-session-notes.md`
**Mockup:** https://claude.ai/artifact/U7EnzRih5RgysCKKxVHG1q (simplified drawing; if it differs from this text, this spec wins)
**Status:** Draft for owner review. Check **(owner decision)** items before coding.

---

## 0. Inspection basis

Read: `ui/context_dialog.py`, `ui/overlay.py`, `ui/footer.py`, `ui/settings_dialog.py`, `ui/tray.py`, `ui/app.py`, `ui/viewmodel.py`, `llm/session_context.py`, `llm/service.py`, `runtime.py`, `session.py`, `tests/ui/test_overlay_manual.py`. Tests and the app were **not run**. Windows behaviour is not verified; see **[VERIFY]**.

## 1. Problem

- Session notes can be added before Start, but only through ☰ or the tray, so it is easy to miss.
- Text typed in the dialog is lost if the user closes it without pressing **Add pasted text**.
- Settings has no place for notes.

**Goal:** before the first Start, the user sees an obvious way to add notes or skip. During a session, notes are editable in Settings.

## 2. Scope

**In:** notes card, shared notes editor, notes summary row, Settings section, Session notes dialog, tray item, tests, README paragraph.
**Out:** `SessionContext`, prompts, LLM service, events, saving notes to disk, PDF/DOCX import, redesign of the rest of Settings (the collapsed rows in the mockup are not built).

## 3. Decisions

| # | Decision |
|---|---|
| D1 | The card is shown once per app launch, before the first Start |
| D2 | **Skip** or **Done** returns to the existing start screen. Neither starts listening |
| D3 | Unadded text is never silently lost: Done, Save and Start add it first |
| D4 | One `NotesEditor` widget serves the card, the dialog and Settings |
| D5 | Note changes apply immediately. Settings **Cancel** does not undo them |
| D6 | Notes stay in memory only. Stop and restart keep them; Clear session and Quit remove them (as today) |
| D7 | The overlay may take focus while the card is visible, so the user can type **(owner decision, extends M7b D8)** |

## 4. Flow

```
App launch ─► Notes card ─┬─ Skip ──────────► Start screen  [No session notes · Add]
                          └─ add… ─ Done ───► Start screen  [Session notes: 2 · Edit]
Start screen ─► Start listening ─► Settings ▸ Session notes (also ☰ and tray)
Stop ─► Start screen with summary row (the card does not return)
```

## 5. Components

### 5.1 `NotesEditor` (new, `ui/notes_editor.py`)

`NotesEditor(QWidget)`, built from `runtime.session_context`.

Top to bottom:
1. List of notes, each with a label, size and **×** (36×36 minimum). Scrolls; hidden when empty.
2. Plain-text box. Placeholder: `Type or paste here, or drop a .txt / .md file`.
3. **Add note**, **Paste**, **Add file…**
4. Message line for errors.
5. `5,140 of 40,000 characters`.

Behaviour:

| Action | Result |
|---|---|
| Add note | `add_text(box)`; clear box on success, keep text on error |
| Paste | Add clipboard text directly as a note. Empty clipboard: "Clipboard has no text." |
| Add file… | `getOpenFileNames`, `*.txt *.md`; call `add_file` for each |
| Drop files | Same as Add file. Report each rejected file by name; keep the accepted ones |
| × | `remove(index)` |

After every successful change: `runtime.set_documents(context.documents())`, refresh, emit `changed`.

Public API: `has_pending() -> bool` (box has non-blank text), `commit_pending() -> bool` (`True` if nothing pending or added), `discard_pending()`, `refresh()`.

Rules:
- Labels: files use the file name. Notes named `pasted` show the first line, cut to about 30 characters. This is display only; do not change the stored name.
- The box is a `QPlainTextEdit` subclass. Override `canInsertFromMimeData` / `insertFromMimeData` so dropped files are loaded and not inserted as URLs.
- All its buttons use `setAutoDefault(False)`, so Enter does not trigger them inside a dialog.
- Never log note text or names.

### 5.2 Notes card (new, `ui/notes_card.py`)

- Title: **What should Claude know?**
- Hint: `Your CV, product facts, prices or the agenda. Answers will use them.`
- `NotesEditor`
- Footnote: `Optional. Sent to Anthropic with your questions. Not saved to disk.`
- One full-width button:

| State | Label | Style |
|---|---|---|
| No notes, box empty | `Skip, continue without notes` | normal |
| Box has text | `Done` | primary |
| Notes added, box empty | `Done, N notes added` (`1 note added`) | primary |

The button calls `commit_pending()`. On failure (for example over 40,000 characters) the card stays open and shows the error.

### 5.3 Overlay changes (`ui/overlay.py`)

- Add `show_notes_card()` and `finish_notes_card() -> bool`.
- `ui/app.py` calls `show_notes_card()` after building the window, **not** in demo mode. The constructor does not show it, so existing tests keep their layout.
- While the card is visible: header and banner stay; hide splitter, input panel, footer and the `ask_hint` label.
- `request_start()` first calls `finish_notes_card()` and returns if it fails. This covers Start from the tray.
- `open_input()` (button or hotkey) finishes the card first, and does nothing if that fails.
- On `SessionCleared`: discard pending text and refresh editor and summary. Do not show the card again.

**Focus.** Replace the two direct `WindowDoesNotAcceptFocus` changes with one method, `_update_focus_policy()`: the window accepts focus when the card **or** the input panel is visible. Call it from `show_notes_card`, `finish_notes_card`, `open_input` and `close_input`. Call `show()` after changing the flag only if the window was already visible.

**Button height.** `_sync_manual_action_heights()` forces every `QPushButton` to 36 px. Exclude the card's primary button (52 px).

### 5.4 Summary row

A flat, full-width button directly above the footer:

| Notes | Text |
|---|---|
| 0 | `No session notes · Add` |
| 1 or more | `Session notes: N · Edit` |

- Visible only when the card is closed and the state is `idle` or `error`.
- Click opens the Session notes dialog.
- Refresh after the dialog or Settings closes, after the card closes and on `SessionCleared`.

### 5.5 Session notes dialog (`ui/context_dialog.py`)

Replace its contents with `NotesEditor`, the privacy footnote and a **Done** button. Done calls `commit_pending()` and closes on success. Esc or the window close button discards pending text.

### 5.6 Settings (`ui/settings_dialog.py`)

- Add a **Session notes** group as the first section, using `NotesEditor`.
- Under the title: `Added right away, no Save needed. Used from the next answer.`
- **Save**: call `commit_pending()` before saving. On failure, stay open.
- **Cancel**: discard pending text. Notes already added remain (D5).
- Put the dialog body in a `QScrollArea` with Save/Cancel outside it. Limit height to the available screen so the buttons stay reachable.

### 5.7 Tray

Rename **Notes…** to **Session notes…** and route it to `window._show_notes`, so the summary row refreshes. Remove the separate dialog creation in `app.py`.

## 6. When notes take effect

No core changes are needed.

- Before Start: `AnswerService.start()` reads `session_context.documents()`.
- During a session: `runtime.set_documents()` updates the service.
- An answer already streaming keeps the old notes.
- The next question, **Retry**, **Shorter** and **Longer** use the current notes (`regenerate()` reads `self._documents`).

## 7. Implementation order

1. **[VERIFY] first:** a throwaway check that the frameless overlay accepts typing after removing the focus flag, keeps position and opacity, and returns to no-focus afterwards. If it fails, stop and ask the owner. Fallback: card with Paste and Add file only, no text box.
2. `NotesEditor` with tests.
3. Use it in the Session notes dialog.
4. Notes card and focus policy.
5. Summary row.
6. Settings section and scroll area.
7. Tray, `app.py`, README.

## 8. Tests

New `tests/ui/test_notes.py` (offscreen Qt):

- Add, remove and over-limit: list, counter and `set_documents` calls are correct; rejected text stays in the box.
- Paste with empty and non-empty clipboard.
- Mixed file drop: `.md` accepted, `.pdf` rejected with its name.
- Card button label in all three states.
- Skip adds nothing and restores footer and splitter.
- Done with pending text adds exactly one note.
- Over-limit pending text blocks Done and Start; `start_listening` is not called.
- `open_input()` while the card is open closes the card.
- Focus flag: off with the card open, restored after closing.
- Summary row: text for 0, 1 and 2 notes; hidden while listening; updates on `SessionCleared`.
- Settings: Save commits pending text; Cancel discards it and keeps added notes.

`FakeRuntime` needs `session_context` and `set_documents`. All existing tests must pass.

## 9. Acceptance on Windows 10

- [ ] Fresh launch shows the card. Skip leads to the usual start screen.
- [ ] Type text, press Done: the row shows 1 note and an answer can use it.
- [ ] Drag a `.md` file from Explorer onto the card **[VERIFY]**.
- [ ] Add file… opens in front of the always-on-top overlay **[VERIFY]**.
- [ ] After the card closes, clicking the overlay does not take focus from Zoom/Meet.
- [ ] Add a note in Settings while listening; the next answer uses it and listening does not restart.
- [ ] Stop and Start keep the notes. Clear session removes them.
- [ ] Card and Settings are usable at 360×520 and at 150 % display scaling.
- [ ] No note text or file names appear in logs or in `ui-settings.json`.
