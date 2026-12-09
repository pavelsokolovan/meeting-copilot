# M0 --- Python Application Skeleton

**Product:** Meeting Copilot\
**Milestone:** M0 --- Skeleton\
**Source of truth:** `Meeting Copilot — Implementation Plan`\
**Target platform:** Windows 10 x64\
**Python:** 3.11\
**Status:** Implementation specification for GitHub Copilot

------------------------------------------------------------------------

## 1. Purpose

M0 establishes the smallest runnable foundation for the planned Meeting
Copilot desktop application.

The application is a Windows desktop tool that will eventually listen to
remote meeting audio through WASAPI loopback, transcribe it, detect
questions, request short answers from Claude, and display them in a
PySide6 always-on-top overlay.

M0 must **not** implement the audio pipeline, speech recognition,
question detection, LLM integration, or desktop overlay yet. Those
belong to later milestones in the implementation plan.

M0 must deliver the foundation those modules will use:

-   Python project/package structure;
-   application entry point;
-   configuration loading and validation;
-   typed application events and an in-process EventBus;
-   structured application logging;
-   safe handling of local configuration and secrets;
-   developer setup and run instructions;
-   automated tests.

The goal is a small, working, verifiable application foundation---not a
large framework or speculative architecture.

## 2. Source-plan decisions to preserve

The implementation must follow these decisions from the existing
implementation plan.

  -----------------------------------------------------------------------
  Concern                             Decision
  ----------------------------------- -----------------------------------
  OS                                  Windows 10 x64

  Runtime                             Python 3.11

  Application style                   Modular Python application

  Main modules                        `audio`, `stt`, `llm`, `ui`, plus
                                      core/orchestration

  First UI technology                 PySide6, introduced in the UI
                                      milestone

  Core/UI boundary                    Headless core publishes typed
                                      events through an in-process
                                      EventBus

  Configuration                       `config.toml`, validated with
                                      Pydantic

  Secrets                             `.env` and/or Windows Credential
                                      Manager via `keyring`; never commit
                                      secrets

  Tests                               `pytest`, `pytest-asyncio`

  Initial run command                 `python -m copilot`
  -----------------------------------------------------------------------

Do not replace this stack with Java, Spring, React, Angular, Electron,
or a web application.

Do not change the product into a meeting-management CRUD application.
The intended product is a live meeting assistant.

## 3. M0 scope

### Included

1.  Python package and project layout.
2.  Dependency and development-tool configuration.
3.  `python -m copilot` entry point.
4.  TOML configuration loading.
5.  Pydantic configuration validation and useful validation errors.
6.  Typed event dataclasses.
7.  In-process EventBus with a small, documented API.
8.  Logging setup with useful startup and error logs.
9.  `.gitignore` covering virtual environments, secrets, caches, logs,
    build artifacts, and local user data.
10. README with Windows 10 setup, configuration, run, and test
    instructions.
11. Unit and integration tests for the M0 behavior.

### Explicitly excluded

Do not implement these in M0:

-   WASAPI loopback audio capture or device selection;
-   audio resampling, WAV recording, or replay;
-   voice activity detection;
-   Deepgram client or WebSocket connection;
-   faster-whisper model loading or inference;
-   STT backend selection or fallback manager;
-   question detection;
-   Claude/Anthropic API calls;
-   prompts or knowledge-base retrieval;
-   PySide6 overlay, tray icon, settings window, or hotkeys;
-   WebSocket bridge;
-   installer or packaging.

Do not add fake implementations that claim to perform these functions.
Future modules may be represented in the package layout only where doing
so is useful and does not create empty layers or unnecessary
boilerplate.

## 4. Expected repository structure

Use the following as the target starting structure. Small
implementation-level adjustments are acceptable if the same
responsibilities remain clear.

``` text
meeting-copilot/
├── pyproject.toml
├── config.toml
├── .env.example
├── .gitignore
├── README.md
├── prompts/
│   ├── sales.md
│   ├── language_helper.md
│   ├── interview_practice.md
│   └── notes.md
├── knowledge/
│   └── .gitkeep
├── src/
│   └── copilot/
│       ├── __init__.py
│       ├── __main__.py
│       ├── config.py
│       ├── events.py
│       ├── core.py
│       └── logging_utils.py
└── tests/
    ├── test_config.py
    ├── test_events.py
    ├── test_logging_utils.py
    └── test_app_startup.py
```

The folders and files for future modules (`audio`, `stt`, `detect`,
`llm`, `ui`, `bridge`, and `tools`) should be introduced when their
first milestone implements real behavior. Do not create large
collections of empty modules just to mirror the final architecture.

Use a `src` layout and configure the package so `python -m copilot`
works after the documented installation step. For local development,
document the appropriate editable install command.

## 5. Functional requirements

### 5.1 Application entry point

Command:

``` powershell
python -m copilot
```

Expected behavior:

1.  Load configuration from the documented default location.
2.  Validate configuration.
3.  Initialize logging.
4.  Initialize the core application foundation.
5.  Log a clear startup message, including the application name and
    version.
6.  Exit cleanly when startup succeeds.

M0 does not need to run an endless event loop or open a GUI. It should
be a simple, deterministic startup path that can be tested and run from
a terminal.

If configuration is invalid, print/log a concise actionable error and
exit with a non-zero status. Do not display a raw stack trace for an
expected configuration error.

The entry point must be thin. Keep configuration, logging, and core
initialization in their respective modules.

### 5.2 Configuration loader

Use TOML as the user-facing configuration format and Pydantic for
parsing and validation.

Provide a default `config.toml` based on the source plan. At minimum,
support these settings:

``` toml
[audio]
output_device = "default"
sample_rate = 16000

[stt]
backend = "auto"
language = "pl"
deepgram_model = "nova-3"
deepgram_budget_minutes = 25000

[stt.local]
model = "small"
compute_type = "int8"
cpu_threads = 4
vad_silence_ms = 700
max_utterance_s = 15

[detect]
mode = "questions"
merge_window_s = 1.5

[llm]
model = "claude-haiku-5-5"
max_tokens = 300
context_turns = 6
mode = "sales"

[ui]
opacity = 0.9
font_size = 16
```

These are initial defaults from the plan, not a promise that every
setting is consumed in M0. M0's responsibility is to parse and validate
them, making the validated configuration available to the application.

Validation requirements:

-   `stt.backend`: `auto`, `deepgram`, or `local`.
-   `stt.language`: `pl`, `en`, `ru`, or `uk`.
-   `detect.mode`: `questions` or `answer_all`.
-   `llm.mode`: `sales`, `language_helper`, `interview_practice`, or
    `notes`.
-   Numeric values must have sensible positive/range constraints.
-   Unknown keys should be handled consistently and documented. Prefer
    rejecting unknown keys so configuration typos are not silently
    ignored.
-   Configuration errors must identify the relevant field and expected
    value.

Configuration loading requirements:

-   Support an explicit config path for tests and future tooling.
-   Have a documented default config path for normal local use.
-   Do not overwrite an existing user config automatically.
-   Keep secrets out of `config.toml`.
-   Do not log secret values.
-   `.env.example` may document required future environment variable
    names, but must contain placeholders only.

Use the Python standard library `tomllib` for reading TOML on Python
3.11. Do not add a TOML dependency unless a specific requirement
justifies it.

### 5.3 Typed events

Create event dataclasses in `events.py` for the event contract defined
in the implementation plan:

-   `AudioLevel(rms)`
-   `TranscriptPartial(text, lang, t)`
-   `TranscriptFinal(text, lang, t_start, t_end)`
-   `QuestionDetected(text, reason)`
-   `AnswerStarted(question_id)`
-   `AnswerDelta(question_id, text)`
-   `AnswerDone(question_id, timings)`
-   `StatusChanged(component, state, detail)`
-   `ErrorEvent(component, message, recoverable)`

Requirements:

-   Use Python dataclasses and type annotations.
-   Keep event objects simple data carriers; no UI or provider logic in
    them.
-   Use appropriate types for timestamps and timing data; document the
    choice.
-   Define the allowed `QuestionDetected.reason` values from the plan:
    `punctuation`, `keyword`, `manual`, `all`.
-   Avoid speculative event types not required by the plan.

The events must be importable without importing PySide6, audio
libraries, Deepgram, faster-whisper, or Anthropic.

### 5.4 In-process EventBus

Implement a small synchronous in-process EventBus suitable for the
initial architecture.

Minimum API (names may vary slightly, but document the final API):

-   subscribe to an event type;
-   unsubscribe a previously registered handler;
-   publish an event to handlers subscribed to its type.

Requirements:

-   Handlers receive the event object.
-   A handler subscribed to a specific event type should receive events
    of that type.
-   Define and test the behavior when a handler raises an exception. One
    failing subscriber must not silently prevent unrelated subscribers
    from receiving the event; log the failure and continue, or document
    a deliberately chosen alternative.
-   Avoid hidden global singleton state. The application should be able
    to create and own an EventBus instance.
-   Keep the implementation thread-safe enough for
    subscription/publication from the application's planned worker/UI
    boundaries, or explicitly document that M0's EventBus is
    single-threaded and defer thread-safety until the first concurrent
    producer requires it. Do not claim thread safety unless tested.
-   Do not introduce Rx, Kafka, Redis, or another messaging framework.

The EventBus must be independent of the UI framework.

### 5.5 Logging

Implement `logging_utils.py` to configure application logging.

Requirements:

-   Use Python's standard `logging` module.
-   Log to the console in development.
-   Support a local rotating log file, with its path and rotation policy
    documented.
-   Avoid adding third-party logging libraries in M0.
-   Include timestamps, severity, and logger/module name.
-   Never log API keys, `.env` contents, or other secrets.
-   Do not log transcript/audio content in M0.
-   Avoid attaching duplicate handlers if logging configuration is
    invoked more than once.
-   Make logging initialization testable.

A successful startup should produce a clear message that makes visible
progress in the terminal.

## 6. Agile implementation increments

Implement only one increment at a time. Every increment must build/run,
have tests, and be independently reviewable.

### Increment 0.1 --- Python package and executable shell

**Implement** - `pyproject.toml` with Python 3.11 requirement and
package configuration. - `src/copilot` package. - Minimal
`__main__.py`. - Minimal application startup function. - Initial README
with Windows venv and editable-install instructions.

**Acceptance criteria** - A clean Python 3.11 environment can install
the project in editable mode. - `python -m copilot` executes
successfully. - The command prints/logs a recognizable Meeting Copilot
startup message. - A basic automated test verifies the startup
function/entry point behavior. - No audio, network, GUI, or LLM
dependency is required to start.

**Visible progress** - The user can run the application from PowerShell
and see a clear startup banner/log output.

### Increment 0.2 --- Configuration and validation

**Implement** - Pydantic configuration models. - TOML loader. - Default
`config.toml`. - `.env.example` with placeholders only, if needed. -
Clear validation errors.

**Acceptance criteria** - Valid sample configuration loads into typed
settings. - Invalid enum values are rejected. - Invalid numeric values
are rejected. - Missing config behavior is deterministic and
documented. - Tests can load configuration from a temporary file. - No
secrets are printed or logged.

**Visible progress** - Add a documented config-check/startup output that
confirms which config file was loaded and that validation succeeded,
without displaying secret values.

### Increment 0.3 --- Event contracts and EventBus

**Implement** - Event dataclasses. - EventBus
subscribe/publish/unsubscribe. - Defined subscriber-exception
behavior. - Minimal core initialization that owns an EventBus instance.

**Acceptance criteria** - Each event can be instantiated and imported
without UI/provider dependencies. - Subscribers receive the correct
event types. - Unsubscribe prevents subsequent delivery. - A failing
handler does not prevent other handlers from receiving the event, if
using the continue-and-log policy. - Tests cover normal delivery,
unsubscribe, and handler failure. - No global singleton is required.

**Visible progress** - Add a small deterministic startup self-check or
test/demo command that publishes a harmless status event to a sample
subscriber and prints a concise confirmation. Keep demo behavior
separate from normal application startup if it would otherwise clutter
the normal run.

### Increment 0.4 --- Logging and integrated startup

**Implement** - Console and rotating file logging. - Integrate
configuration, EventBus creation, and logging in the application startup
flow. - Improve startup/error reporting. - Update README and
`.gitignore`.

**Acceptance criteria** - Normal startup initializes configuration,
logging, and the core EventBus. - A startup message is visible in the
console. - A log file is created in the documented local log
directory. - Calling logging setup twice does not duplicate log
output. - Invalid configuration exits non-zero with a useful message. -
Tests verify logging setup without relying on a particular developer
machine's home directory. - No secrets or meeting content are logged.

**Visible progress** - `python -m copilot` starts the integrated
application foundation and reports its initialized components.

### Increment 0.5 --- Clean-checkout verification and handover

**Implement** - Fix defects found during the previous increments. -
Verify setup instructions from a clean checkout. - Add/update tests for
startup integration. - Finalize README with exact PowerShell commands.

**Acceptance criteria** - All M0 tests pass. - Package installation
succeeds on Python 3.11 / Windows. - `python -m copilot` works from the
documented environment. - `.gitignore` excludes `.venv`, `.env`,
`__pycache__`, `.pytest_cache`, logs, generated local data, and build
artifacts. - No secrets, virtual environment, or generated log files are
committed. - The README accurately describes what exists and what is not
implemented yet.

## 7. Testing strategy

Tests are added with the increment that introduces the behavior.

Use:

-   `pytest` for tests;
-   `pytest-asyncio` only when async tests are actually introduced;
-   temporary directories/files for config and logging tests;
-   standard mocks/fakes where appropriate.

M0 tests must not require:

-   a live Zoom or Google Meet call;
-   an audio device;
-   Deepgram credentials;
-   Anthropic credentials;
-   internet access;
-   a GPU;
-   a PySide6 GUI session.

Suggested test coverage:

  -----------------------------------------------------------------------
  Area                                Tests
  ----------------------------------- -----------------------------------
  Startup                             Application startup succeeds with
                                      valid config and returns/fails
                                      predictably with invalid config

  Config                              Defaults, valid TOML, invalid
                                      enums, invalid ranges, missing
                                      file, unknown keys

  Events                              Dataclass construction and typed
                                      fields

  EventBus                            Subscribe, publish, unsubscribe,
                                      handler failure policy

  Logging                             Console/file setup, repeated
                                      initialization, no duplicate
                                      handlers
  -----------------------------------------------------------------------

## 8. Definition of Done

An increment is done only when:

-   [ ] Its acceptance criteria pass.
-   [ ] Tests are added/updated and pass.
-   [ ] `python -m copilot` still runs where applicable.
-   [ ] The code follows the existing module boundaries.
-   [ ] No out-of-scope integrations or placeholder implementations were
    added.
-   [ ] README and configuration examples match actual behavior.
-   [ ] No secrets or local machine artifacts are committed.
-   [ ] The change is small and can be reviewed independently.
-   [ ] A meaningful Git commit is created after review/approval.

Do not mark an increment complete merely because Copilot generated code.

## 9. Instructions for GitHub Copilot Agent

Treat this document and the existing Meeting Copilot implementation plan
as the implementation contract.

1.  Inspect the repository and existing files before making changes.
2.  Read this entire M0 specification and the existing implementation
    plan.
3.  Preserve the plan's Python 3.11, Windows 10, modular architecture,
    headless core/EventBus, and PySide6-later direction.
4.  Implement **Increment 0.1 only**.
5.  Before coding, report a concise plan listing files to create/change
    and verification commands.
6.  Implement the increment.
7.  Run tests and build/install checks available for the increment. Fix
    failures before reporting completion.
8.  Report:
    -   implementation summary;
    -   files created/changed;
    -   exact commands run;
    -   test results;
    -   how to run the application and observe its output;
    -   deviations or unresolved issues.
9.  Stop and wait for explicit approval before starting Increment 0.2.
10. Do not implement all M0 increments in one pass.
11. Do not add Java, Spring, React, Angular, a web server, or a browser
    UI.
12. Do not implement future milestone functionality early.
13. If this specification conflicts with the original implementation
    plan, identify the conflict and ask for clarification instead of
    silently choosing a new architecture.

## 10. M0 completion outcome

M0 is complete when a developer can set up the Python 3.11 project on
Windows, run `python -m copilot`, load and validate the TOML
configuration, initialize logging and an in-process EventBus, and verify
these foundations through automated tests.

The application will not yet capture audio or display the PySide6
overlay. Those are later milestones. M0's visible result is a working
Python application startup with clear console/log output and tested
internal foundations.

------------------------------------------------------------------------

## 11. Boundary with M1

M1 in the source plan is the audio milestone. It should add actual
WASAPI loopback capture, conversion to 16 kHz mono PCM16, device
selection, WAV recording, and WAV replay.

M0 should leave the project ready for that work, but must not implement
it.
