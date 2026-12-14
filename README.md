# Meeting Copilot

Meeting Copilot is a Windows desktop assistant for permitted live meetings.
M5 adds final-transcript question detection, turn merging, manual triggers, and
bounded in-memory conversation context on top of the M0–M4 foundation. M6 adds
streaming Claude answers and session-only reference notes. The desktop overlay
with tray, global hotkeys and settings is available in M7. M7a adds mouse-first
manual asking, transcript selection and optional privacy-gated miss recording.

## Requirements

- Windows 10 x64
- Python 3.11 or later
- PowerShell

## Setup from PowerShell

From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

M3 targets Python 3.11 on Windows 10. The core and hardware-independent tests
also run in this checkout's Python 3.14 environment; the optional faster-whisper
and WebRTC VAD installation and real-model path have not been validated on
Python 3.14.

## Run

```powershell
python -m copilot
```

M0 loads `config.toml`, validates it, initializes application logging and a
local rotating log file, creates the core foundation, and prints a startup
banner. It then exits cleanly. It does not start a background loop, open a
window, access a network, or require audio devices or API credentials.

## M1 audio

M1 adds device listing, WASAPI loopback capture, canonical WAV recording,
and WAV replay. Audio dependencies are optional and normal M0 startup does
not load or initialize them.

Install the audio and local STT extras from PowerShell on Windows:

```powershell
python -m pip install -e ".[dev,audio,stt-local]"
```

List loopback devices:

```powershell
python tools/list_devices.py
```

Record the configured default or exact-named loopback output:

```powershell
python tools/record_loopback.py --seconds 15 --output .\recordings\sample.wav
```

Existing files are protected. Use `--overwrite` only when replacement is
explicitly intended.

Replay a canonical or supported PCM WAV through the audio-source contract:

```powershell
python tools/replay.py .\recordings\sample.wav
python tools/replay.py .\recordings\sample.wav --fast
```

Replay defaults to real-time pacing. Recording output is mono, 16 kHz,
16-bit uncompressed PCM. Capturing meeting audio may require participant
consent and must comply with local law, meeting-platform rules, and
organizational policy.

The replay CLI validates frame flow and reports progress; it does not play
audio through the speakers. Listen to the recording in a media player to
verify audible playback.

## Local transcription (M3)

M3 uses faster-whisper on CPU with int8 inference and WebRTC VAD. Neither
package is imported by normal application startup. Models are downloaded
explicitly and are required before transcribing; live sessions do not download
models. The default `stt.backend = "auto"` selects Deepgram only when the key
and cloud extra are available; otherwise it selects local Whisper. M4's STT
manager falls back to local Whisper if cloud startup or its bounded reconnect
attempts fail, or when the configured soft usage budget is reached. Set
`stt.backend = "local"` for offline local transcription or `deepgram` to
require cloud streaming without automatic provider fallback.

Download the configured model (default `small`) while online:

```powershell
python tools/download_model.py
python tools/download_model.py --model base
```

WAV transcription is fast and lossless by default; `--realtime` paces the
source at 20 ms per frame:

```powershell
python tools/transcribe.py --wav .\recordings\sample.wav --language pl
python tools/transcribe.py --wav .\recordings\sample.wav --language en --realtime
```

Transcribe live system output using the configured loopback device:

```powershell
python tools/transcribe.py --live --language en
```

Live capture displays a consent reminder. Capture only with any required
participant consent and in accordance with local law, meeting-platform rules,
and organizational policy. Ctrl+C stops cleanly. Transcript text is printed
to the console only; application logs contain timings and operational
diagnostics, not transcript text or audio.

Benchmark all selected models on the same VAD-segmented sample:

```powershell
python tools/bench_whisper.py --models base,small --wav .\local\stt-samples\en.wav --language en --threads 2,4
```

Only models already downloaded are tested. The report includes model load
time, per-utterance p50/p95, total real-time factor, and logical core count.
Benchmark and language-acceptance results are hardware- and sample-dependent;
no model choice or latency target has been certified yet. Record the first
Windows CPU run here before selecting the default model:

| Model | Threads | Load time | p50 / p95 per utterance | Total RTF | Notes |
|---|---:|---:|---:|---:|---|
| base | 2 | 2.14s | 1.49s / 1.49s | 0.198 | `en.wav`; 1 utterance, 7.52s speech; 8 logical cores; preliminary |
| base | 4 | 0.65s | 1.21s / 1.21s | 0.160 | Same sample; preliminary fastest result |
| small | 2 | 1.89s | 5.58s / 5.58s | 0.742 | Same sample; preliminary |
| small | 4 | 2.01s | 5.93s / 5.93s | 0.789 | Same sample; preliminary |

These initial results contain only one utterance, so p50 and p95 are not
meaningful percentiles yet. `base` with 4 threads was fastest in this run, but
keep `small` as the configured default until accuracy is compared and a
multi-utterance benchmark plus live test confirm the tradeoff. Load times can
vary with cache state.

Keep permitted test samples under the ignored `local/stt-samples/` directory.

The local VAD segments 20 ms frames, retains up to 200 ms pre-roll and
trailing silence, closes after the configured silence interval, and forces a
cut at the configured utterance cap. Live inference uses a bounded queue and
may drop the oldest waiting utterance under load; WAV transcription applies
backpressure and does not drop utterances.

## Question detection and context (M5)

Question detection consumes final transcripts only. It merges nearby finals,
recognizes questions in Polish, English, Russian, and Ukrainian, supports the
`questions` and `answer_all` trigger modes, and retains a bounded in-memory
history for the future answer generator. M5 does not call an LLM or display a
UI; context is not written to logs or files.

Run the detector on sentence fixtures without audio hardware, a model, or a
network connection:

```powershell
python tools\detect_questions.py --sentences .\local\detect\en.txt --language en --show-skipped
```

Each non-empty line is one final transcript. Lines may optionally start with
stream timestamps in `start-end|text` form; untimed lines are spaced two
seconds apart. For example, `10.0-11.5|Tell me about` followed by
`12.5-14.0|your experience with Python` is merged with the default
`detect.merge_window_s = 1.5`. Use `--mode answer_all` to trigger on any turn
of at least four words, or `--merge-window` to override the configured
interval. `--show-skipped` prints turns that did not trigger.

Run detection on a WAV through the existing STT path (the configured local
model must already be downloaded for offline mode):

```powershell
python tools\detect_questions.py --wav .\local\stt-samples\en.wav --language en --backend local
```

The tool accepts the same `--backend`, `--model`, and `--realtime` options as
`tools\transcribe.py`. `--language` and `--mode` default to `config.toml`.
Transcript text is shown in the console only.

The M7 overlay exposes global hotkeys for manual answer triggering, answer
cancellation, copying, pause/resume and showing or hiding the window.
Application code can also invoke `TurnAggregator.trigger_manual()` after
starting the aggregator; it returns `False` when there is no turn to answer
and otherwise publishes a `manual` `QuestionDetected` event. Call `close()`
at session end and `context.reset()` when the session's in-memory history is
no longer needed.

Run the M5 checks with:

```powershell
python -m pytest -q tests\detect
python -m pytest -q tests\llm
python -m pytest -q tests\test_detect_lazy_imports.py
```

## Claude answers (M6)

Install the optional LLM dependency:

```powershell
python -m pip install -e ".[dev,llm]"
```

Set `ANTHROPIC_API_KEY` in the `.env` file beside `config.toml`, or set it in
your environment. A process environment value takes precedence over `.env`.
Never share or commit the key. `config.toml` selects the model and answer mode.
The default is `meeting_copilot`, which uses the model's general knowledge and
reasoning to answer questions, with session notes and recent conversation as
optional additional context. Missing or unrelated notes must not prevent an
answer. All answering modes follow this policy, without inventing personal or
company-specific facts, prices, terms, or commitments. Use `--mode sales` for
sales-oriented replies; `notes` remains a conversation summarizer rather than
a question-answering mode. `language_helper` suggests replies in the detected
call language.

Ask a question without a microphone or STT model:

```powershell
python tools\answer.py --text "What is the Pro plan price?" --language en --context-text 'The Pro plan costs $25 per user each month.'
```

Use several `--text` values to provide recent conversation before the
question. Use `--context-file` for a UTF-8 `.txt` or `.md` file stored
anywhere on your computer, or repeat `--context-text` for pasted notes. These
notes stay in memory for the run; the program does not copy them into the
repository or write them to disk. The total context limit is 40,000 characters.

Try a different mode or language:

```powershell
python tools\answer.py --text "Jakie są warunki?" --language pl --mode language_helper --context-text "The service renews monthly."
```

Replay audio or listen to permitted live system audio. For local transcription,
install the audio and local STT extras and download the selected Whisper model
first. Deepgram requires the STT cloud extra and sends captured audio to that
provider.

```powershell
python -m pip install -e ".[dev,llm,audio,stt-local,stt-cloud]"
python tools\answer.py --wav .\local\stt-samples\en.wav --language en --backend local
python tools\answer.py --live --language en --backend local
```

The tool streams answer text and prints first-token time, total time, token
usage, prompt-cache usage, retries, and truncation status. If the context is
longer than 512 tokens, ask twice within five minutes and check the second
answer's `cache read` count. Responses are sent to Anthropic. The question,
recent transcript history, and any supplied notes leave your computer; use the
tool only with permitted content and required participant consent. Neither
prompts, transcripts, answers, notes, API keys, nor document names are written
to application logs.

### Manual M6 test steps (Windows PowerShell)

1. Install `.[dev,llm]`. Open `.env` beside `config.toml` and add
   `ANTHROPIC_API_KEY=your-key` (replace the example text with your key).
   Keep the file private and do not commit it.
2. Run the English typed question command above. Check that answer words arrive
   in pieces (not all at once), followed by one timing line.
3. Run this same kind of question with `--language pl`, then `en`, `ru`, and
   `uk`. Check that each answer uses the selected language.
4. Give the app a note with a fact, then ask for it:

   ```powershell
   python tools\answer.py --text "What does Pro cost?" --language en --context-text 'Pro costs $25 per month.'
   ```

   The default `meeting_copilot` mode should use the supplied note and avoid
   guessing. To check the stricter sales behavior, add `--mode sales`; then ask
   for a fact not in the note and check that it says the information is missing.
5. Create a small UTF-8 note outside this repository, then use it with
   `--context-file`:

   ```powershell
   New-Item -ItemType Directory -Force C:\Temp | Out-Null
   'The Pro plan costs $25 per user per month.' | Set-Content -Encoding utf8 C:\Temp\meeting-notes.md
   python tools\answer.py --text "What does Pro cost?" --context-file C:\Temp\meeting-notes.md
   ```

   Check that the answer uses the note. Try a `.pdf` file and check that the
   tool tells you to paste its text instead.
6. To check prompt caching, use notes longer than about 512 tokens, ask two
   questions within five minutes, and compare the timing lines. The second
   answer should show a non-zero cache-read count when Anthropic serves the
   cached prompt.
7. To check errors, temporarily use a bad key or turn off network access, run a
   typed question, and check for a clear error without a traceback or secret.
   Restore the working key and network afterwards.
8. For audio, install the audio/local-STT extras, download the configured
   Whisper model, then run the WAV example. For live audio, run the live
   example only during a permitted meeting with any required consent. Ask a
   second, different question while an answer is streaming; check that it
   replaces the first answer.

The automated M6 checks use a fake client and do not need a real API key or
network connection:

```powershell
python -m pytest -q tests\llm
python -m pytest -q
```

## Desktop overlay (M7)

Install the optional UI and the components you intend to use:

```powershell
python -m pip install -e ".[dev,audio,stt-local,stt-cloud,llm,ui]"
```

`stt-local` needs the configured Whisper model downloaded before a live session.
Cloud speech recognition and Claude are optional: enter their keys in the
overlay's **Settings** dialog (saved to Windows Credential Manager), or use
environment variables / the `.env` beside `config.toml`. Environment values
take precedence over `.env`, which takes precedence over Credential Manager.
The overlay never displays a key value. `stt.backend = "local"` keeps audio
transcription on-device; Deepgram sends system audio to Deepgram, and Claude
receives questions, recent conversation and any session notes.

Start the app idle:

```powershell
python -m copilot --overlay
```

The original `python -m copilot` command remains a headless initialization
check. The overlay is an ordinary topmost window and is visible in screen
sharing; it does not conceal itself from capture. Each Start from idle shows
no confirmation dialog; the Start tooltip describes the consent and sharing
considerations. Hiding the window or using the tray does not stop listening.

To exercise the real overlay without opening an audio device or contacting a
service, run the scripted demo:

```powershell
python tools\ui_demo.py
```

## Overlay redesign (M7b)

M7b changes the overlay to a compact, mouse-first layout:

- the header contains status, language, the **☰** menu and hide control;
- transcript rows keep stable Ask/edit actions and support selectable text;
- the answer card is resizable by the vertical splitter and owns the answer
  actions, including **Stop answer** while streaming;
- the footer provides **Ask last line**, **2**, **3**, **Type…**, pause/resume
  and one listening stop control;
- hover a transcript line, then click **Ask**; clicking its text does not ask;
- **Type…** opens an editable question box, prefilled from selected text or the
  latest line when available. Click **Send** to ask or **Cancel** to close.
  It is temporarily disabled only while listening starts or stops;
- secondary actions move to the **☰** menu;
- unanswered transcript rows are neutral rather than orange.

The answer panel starts at 280 px, grows proportionally when the window is
resized, and saves its splitter height in
`%LOCALAPPDATA%\MeetingCopilot\ui-settings.json` under `layout.answer_height`.

## Session notes (M7c)

The first launch shows a notes card before listening starts. Notes can be typed,
pasted or loaded from `.txt` / `.md` files, and stay in memory for the session.
Added notes remain available through the start-screen summary, the
**Session notes…** menu and the tray. Pending text is committed before Done or
Start. Clear session and Quit remove notes; Stop and restart do not.

### Manual M7 acceptance steps (Windows)

1. Install the extras above. Run `python tools\list_devices.py` and note an
   active WASAPI loopback output name. For offline acceptance, set
   `stt.backend = "local"` and `audio.output_device` to that exact name in
   `config.toml`; download the configured Whisper model with
   `python tools\download_model.py`. For a Deepgram/Claude test, enter the
   keys in **Settings** instead. Keep real keys out of `config.toml` and Git.
2. Run `python -m copilot --overlay`. Confirm the window opens idle, stays
   above other windows, and does not steal focus from another app. Review the
   Start tooltip's privacy reminder. Move and resize the
   overlay; close it with × and confirm listening continues. Reopen it from
   the tray, then quit from the tray.
3. Use **Settings** to select the output device, backend, Whisper model,
   STT language, Claude model, answer mode, user language, font size and
   opacity. Save, close Settings and reopen it to confirm the values persist.
   Change font size, opacity and mode while running and confirm they apply
   immediately. Change language while listening and confirm the pipeline
   restarts and the transcript display resets. Change device/backend/model and
   confirm Settings offers a restart; choose No, then Stop and Start to check
   that the new values apply.
4. Click Start and play speech or a meeting test recording through the
   selected Windows output. Check that partial text is replaced (not appended),
   final text appears in HEARD, the detected question is highlighted, and
   Claude's answer streams into ANSWER when a valid Anthropic key is configured.
   Without a Claude key or SDK, confirm transcription and detection still
   work and ANSWER explains that Claude is disabled. Confirm the timing line
   appears when an answer completes.
5. Press Pause and check the status changes, no new speech is transcribed, and
   the loopback source resumes cleanly. Resume, then try **Force answer** with
   `Ctrl+Shift+F9` after a final turn; it should answer the latest turn. Use
   `Ctrl+Shift+F10` during a streaming answer to cancel it. Try Regenerate,
   Shorter, Longer and Copy, then paste the copied answer into a temporary
   text field. After detecting several questions, click **Ask** on an earlier
   question in HEARD and confirm a new answer replaces the current one.
6. Add a short note using **Notes**, then ask a question that depends on its
   fact. Confirm the answer uses the note; remove it and confirm the character
   count updates. Add a `.txt` and `.md` file from outside the repository,
   then close and reopen Notes to confirm notes are session-only. Try a `.pdf`
   and confirm the dialog rejects it.
7. Test the tray's Show/Hide, Start/Stop, Pause/Resume, Notes, Settings and
   Quit actions. Double-click the tray icon to toggle the overlay. Test
   `Ctrl+Shift+F8` (toggle), `F9` (force answer), `F10` (cancel), `F11` (copy)
   and `F12` (pause). If another application owns a combination, confirm its
   conflict appears in the overlay and the remaining hotkeys still work.
   An empty hotkey disables that action. The M7a manual shortcuts are configured
   separately in the root `[hotkeys]` section of `config.toml`.
8. Leave the selected output silent for at least 20 seconds while listening;
   confirm the no-system-audio warning appears. Play audio again and confirm
   it clears. Switch from cloud/auto to local and confirm the local-fallback
   banner appears when appropriate. Review the overlay while sharing a screen
   to confirm its contents are visible; use a second monitor if needed.
9. Run the no-device/no-network scripted demo from the repository root:
   `python tools\ui_demo.py`. Confirm partial/final transcripts, a detected
   question, streamed answer text, and the timing line are demonstrated. This
   is a visual preview only: Start/Stop, Pause and STT switching are disabled
   because the demo does not open audio or create a live session.
   Quit, then check `%LOCALAPPDATA%\MeetingCopilot\ui-settings.json`: it may
   contain only geometry and validated setting overrides, never keys, notes,
   transcripts or answers.

### Manual question controls (M7a)

The transcript keeps the latest `detect.retain_turns` lines. Hover a line to
show its **Ask** button; it is hidden on other lines. The footer has
**Ask last line**, **2**, **3** and **Type…**. You can also select text and
click **Ask selection**, or right-click a line for actions such as
**Edit and ask…** and **Ask with previous line**. A ✓ beside a line means its
answer completed. Use **Stop answer** to cancel an answer. These actions work
with the mouse; shortcuts are optional.

While someone is speaking, changing speech text appears in italics at the
bottom of the HEARD panel as **LIVE · UNFINISHED**. It is not a finalized
transcript line yet. The answer card shows only the latest question and answer.
To return to an earlier question, hover its line and click **Ask**, or select
its text and click **Ask selection**; this requests a fresh answer.

The **Clear** button beside **Notes** asks for confirmation, then clears the
transcript, current answer, conversation history, and session notes from memory.
It cancels an answer in progress but keeps listening, so new speech starts a
fresh conversation. It does not delete opted-in miss records already saved to
`local\misses.jsonl`.

The default M7a shortcuts are in `[hotkeys]`: `Ctrl+Alt+Q` asks the last line,
`Ctrl+Alt+A` asks the configured number of lines, `Ctrl+Alt+S` asks selected
text, `Ctrl+Alt+T` opens the text box, `Ctrl+Alt+X` stops an answer, and
`Ctrl+Alt+R` regenerates it. If a shortcut conflicts with your keyboard layout
or another program, change its value or set it to `""`.

#### Manual M7a checks (Windows, mouse first)

1. Start `python -m copilot --overlay`, then click **Start** and play a test
   meeting recording through the selected output device.
2. When a line appears in the transcript, hover it and click **Ask**. Confirm
   an answer starts. If auto-detection skipped the line, it remains neutral;
   Ask appears only while its row is hovered.
3. Use **Ask last** for the newest line, then use **Last 2** for a question
   split across two lines. Confirm the selected lines are joined in one answer.
4. Drag across part of a line or across two lines. Click **Ask ▶** and check
   that only the selected words are sent, not the full source line as extra
   history.
5. Right-click a line. Try **Ask with previous line**, **Edit and ask…**, and
   **Copy text**. Open **Type…**, paste or enter a question, and click **Send**.
6. While an answer is streaming, click **Ask** on an earlier line in HEARD. The
   new answer should replace the current one. Select text from an earlier
   question and click **Ask ▶**; that should also request a new answer.
7. Click **Clear**, then choose **No**. Confirm that the transcript and answer
   stay. Click **Clear** again and choose **Yes**. Confirm the transcript,
   current answer, and session notes are cleared, listening continues, and new
   speech appears as a fresh conversation.
8. Leave the mouse over HEARD while new lines arrive. The list should not move
   under the pointer. Click **↓ N new** to go to the newest line.
9. Keep Zoom or Meet focused and click an overlay button. The call window
   should keep keyboard focus. Open **Type…** to type; click its **Cancel**
   button to return the overlay to no-focus mode.
10. Try the shortcuts shown by the **?** button. They should do the same work
   as the matching mouse controls. Close the app and confirm the shortcuts stop
   working.

Miss recording is off by default. To allow it, set both
`detect.record_misses = true` and `privacy.allow_transcript_logging = true`.
This writes transcript text to `local\misses.jsonl`. Review candidate test
rows with `python tools\misses_to_cases.py`; do not commit real meeting text.

Headless config/startup and optional-import behavior remains covered by
`python -m pytest -q`; UI widget interaction and WASAPI/Win32 hotkey behavior
must be manually verified on the target Windows 10 machine.

## Deepgram streaming transcription (M2)

Install the cloud extra:

```powershell
python -m pip install -e ".[dev,audio,stt-local,stt-cloud]"
```

Both `stt-local` and `stt-cloud` are required for automatic cloud-to-local
fallback. If `stt.backend = "auto"` and either the cloud extra or a key is
missing, the manager selects local Whisper. The `auto` policy also selects
local when its cumulative streamed-audio budget is exhausted. A configured
`deepgram` backend instead reports setup and connection failures.

Put the key in `.env` beside `config.toml`, or set `DEEPGRAM_API_KEY` in the
environment:

```dotenv
DEEPGRAM_API_KEY=your_key
```

Set `stt.backend = "deepgram"` (or use `--backend deepgram`) and transcribe:

```powershell
python tools/transcribe.py --live --backend deepgram --language en
python tools/transcribe.py --wav .\local\stt-samples\pl.wav --backend deepgram --language pl
```

Deepgram WAV input is always paced in real time. Use `--no-partials` to hide
partial transcripts. `--model` is available for local mode only.

**Privacy:** Deepgram mode sends all captured system audio, including sounds
from other applications, to Deepgram as a third party. Participant consent may
be required by local law or organizational policy. API keys, audio, transcript
text, and raw server messages are not written to application logs.

The overlay's **STT** button switches between local Whisper and Deepgram while
a listening session is active. When idle, use **Settings** to choose the
backend that will be selected at the next Start. Switching to Deepgram requires
the cloud extra and API key; captured audio is sent to Deepgram. A manual switch
to Deepgram is allowed even after the soft budget is reached and is reported as
an override.

The manager counts audio seconds successfully sent to Deepgram (including
silence), not wall-clock time or frames merely offered to the provider. It
persists the cumulative count outside the repository at
`%LOCALAPPDATA%\MeetingCopilot\deepgram-usage.json` on Windows. The count
persists across meetings and application restarts. The configured
`deepgram_budget_minutes` is an approximate, application-side soft guardrail;
it is not Deepgram account credit or billing, and the Deepgram console remains
authoritative.

If the usage JSON is corrupt or has an unsupported schema, automatic mode
fails closed to local STT and explicit cloud mode reports the problem. The
manager will not erase or reset the ledger. To repair it, stop transcription,
back up the file, correct it to schema version 1 with a finite non-negative
`total_streamed_seconds`, or deliberately move/delete it to reset the local
counter before starting again.

## Configuration

The default configuration file is `config.toml` in the directory where the
command is run. An explicit path can be supplied to `load_config(path)` for
tools and tests. Missing files raise a clear configuration error.

Unknown configuration keys are rejected. Expected enum values and field names
appear in validation messages. Keep API keys and other secrets in `.env`,
environment variables, or Windows Credential Manager; never put secrets in
`config.toml`. The optional `stt.deepgram_url` key defaults to
`wss://api.eu.deepgram.com/v1/listen` and must use `wss://`. The
`.env.example` file contains placeholders only.

## Logging

Application logs are written to the console and to a rotating file at
`%LOCALAPPDATA%\MeetingCopilot\logs\meeting-copilot.log`. The file rotates at
5 MB and retains three previous files. Transcript text, audio content, secret
values, `.env` contents, and API keys are not logged.

## Test

```powershell
python -m pytest
```

The automated suite uses scripted VAD and fake Whisper models and requires no
audio device, network access, or downloaded model. The M3 specification has
separate Windows acceptance cases for startup, offline transcription, each
supported language, benchmarking, live capture, soak stability and privacy:
[M3 testing steps](./doc/spec/M3-local-stt.md#13-testing). Run them
independently and record only measured results; do not commit samples or
transcripts.
