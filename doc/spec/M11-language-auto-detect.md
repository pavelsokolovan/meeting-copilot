# M11 — Spoken Language Auto-Detection

**Product:** Meeting Copilot
**Foundation:** repo commit `d69d20f`
**Target:** Windows 10 x64, Python 3.11, PySide6
**Commit as:** `doc/spec/M9a-language-auto-detect.md`
**Status:** Draft for owner review. Check **(owner decision)** items before coding.

---

## 0. Inspection basis

Read (mostly in part): `config.py`, `config.toml`, `user_settings.py`, `stt/deepgram_backend.py`, `stt/deepgram_messages.py`, `stt/whisper_backend.py`, `stt/__init__.py`, `detect/question.py`, `detect/pipeline.py`, `manual.py`, `llm/prompts.py`, `session.py`, `runtime.py`, `ui/app.py`, `ui/overlay.py`, `ui/settings_dialog.py`. Tests and the app were **not run**. Items marked **[VERIFY]** need checking.

## 1. Goal

A Settings flag chooses between:
- **Manual** (default): one of `pl`, `en`, `ru`, `uk`, as today.
- **Auto-detect**: the language is detected per utterance, and the question detector and answer follow it.

**Out of scope:** other languages, translating transcripts, changes to prompt files.

## 2. Decisions

| # | Decision |
|---|---|
| D1 | New flag `stt.auto_detect_language`, default `false`. No `"auto"` value in `stt.language` |
| D2 | `stt.language` always holds a real language. In auto mode it is the **fallback** until something is detected |
| D3 | Every transcript event and turn carries one of `pl/en/ru/uk`, never `auto` or another code |
| D4 | An unsupported or missing detection keeps the last detected language |
| D5 | Changing the flag during a session restarts it, like a language change |
| D6 | In auto mode the overlay language selector is disabled, with tooltip "Auto-detect is on (see Settings)" **(owner decision)** |

## 3. Configuration and settings

- `config.py`, `SttSettings`: `auto_detect_language: bool = False`.
- `config.toml`, `[stt]`: `auto_detect_language = false`.
- `user_settings.py`: add `auto_detect_language` to `_OVERRIDE_FIELDS["stt"]`. Without this, saving fails validation.
- `ui/settings_dialog.py`:
  - Checkbox **Auto-detect spoken language** above the language combo.
  - Rename the combo label to **Language**; when checked, **Fallback language**.
  - Include the flag in the `stt` overrides in `_save()`.
- `ui/app.py`: restart the active session if the language **or the flag** changed.
- `ui/overlay.py`: apply D6 on start and after Settings save.
- `session.py`: add the flag to the `session_start` log record.

## 4. Deepgram backend

### 4.1 Request (`deepgram_backend.py`)

| Parameter | Manual | Auto |
|---|---|---|
| `language` | selected | `multi` |
| `language_hint` | not sent | repeated: `en`, `pl`, `ru`, `uk` |
| `endpointing` | `300` | `100` |

Use `urlencode(parameters, doseq=True)`. Read the flag from `settings.auto_detect_language`. Add `auto_detect=true` to the `ready` status detail.

**[VERIFY]** `multi` with these hints works on `api.eu.deepgram.com`. **[VERIFY]** `endpointing=100` does not split questions too much; if it does, use `300`.

### 4.2 Messages (`deepgram_messages.py`)

- `DeepgramUtterance` gets `auto_detect: bool` and `last_language` (starts at `language`).
- Each `FinalizedSegment` stores a word count per `words[].language`.
- Final: pick the supported language with the most words across segments; if none, use `last_language`. Then update `last_language`.
- Partial: same rule over buffered and current words, without updating `last_language`.
- Manual mode ignores `words[].language`.

**[VERIFY]** field names against a captured real response; save it as a test fixture.

## 5. Local Whisper backend

Needed because `backend = "auto"` can fall back to local at any moment.

- Pass `auto_detect` to `WhisperBackend` at both construction sites in `stt/__init__.py`.
- Auto mode: call `model.transcribe(language=None)` and read `info.language` before consuming segments.
- If it is supported and `info.language_probability >= 0.5`, accept it.
- Otherwise transcribe again with the last detected language (initially `stt.language`).
- Publish `TranscriptFinal.lang` with the language actually used.
- Manual mode is unchanged.

**[VERIFY]** the threshold, and the added latency on your CPU with short clips.

## 6. Detection and manual asks

`detect/pipeline.py`:
- `TurnAggregator(..., auto_detect: bool)`, passed from `session.py`.
- Merging: in auto mode do not require `lang == pending.lang`. The merged turn takes the language of the part with more words. This stops a `ru`/`uk` flip from splitting one question.
- `ask_text` with `lang=None` and source turns: use the language of the newest source turn. Without source turns, use the last turn's language.

`manual.py` and `ui/app.py`:
- The `language` callable returns `None` in auto mode (type becomes `str | None`), so asks don't override detected languages.

`ui/overlay.py`:
- Fix existing bug: `_selection_released` uses `self.language.currentText()` (`"UK"`). Use the language of the selected turns in auto mode, and `currentData()` in manual mode.
- Typed-question selector: keeps four languages; defaults to the last detected one in auto mode.

`llm/prompts.py`: no change.

## 7. Implementation order

1. Config, user settings, tests.
2. Deepgram request and message parsing.
3. Aggregator and manual asks.
4. Whisper.
5. Settings and overlay.
6. README paragraph.

## 8. Tests

- Config defaults to `false`; the override saves and reloads.
- URL: both columns of 4.1, including four `language_hint` values.
- Parsing: majority language; unsupported `de` keeps the previous one; no word languages; manual mode ignores them.
- Aggregator: auto merges `uk` + `ru` parts; manual does not.
- Manual ask: auto uses the turn's language; selection never yields uppercase codes.
- Whisper with a fake model: confident, low-confidence and unsupported detection.
- Settings: flag change restarts an active session.

## 9. Acceptance on Windows 10

1. With the flag off, behaviour is the same as before.
2. With it on, replay a clip with a question in each of `pl`, `en`, `ru`, `uk`: each is detected and answered in that language.
3. Switch languages within one session without touching settings.
4. Disconnect the network: local fallback still works in auto mode.
5. Compare manual and auto transcripts of the same Ukrainian clip before relying on auto.

## 10. Risks

| Risk | Mitigation |
|---|---|
| Ukrainian detected as Russian, or the reverse | Manual mode stays the default |
| Short utterances misdetected | Fallback to last language; test with real calls |
| Multilingual streaming costs more than monolingual | Flag is opt-in; check Deepgram's current price |
| Whisper retranscription adds latency | Only on unsupported or low-confidence results |
