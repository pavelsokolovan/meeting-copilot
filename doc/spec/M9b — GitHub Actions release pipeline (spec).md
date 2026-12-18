# M9b — GitHub Actions release pipeline (spec)

Builds the Windows package of Meeting Copilot on GitHub Actions and publishes it as a GitHub Release, so you and your friends download a ZIP from one stable page.

## 1. Goal and scope

**Goal:** pushing a version tag (for example `v0.1.0`) automatically produces a GitHub Release with the app ZIP, its checksum, and release notes. No manual packaging on your machine.

**In scope**

- One workflow file: `.github/workflows/release.yml`
- Version stamping from the tag into the app
- Safety checks on the ZIP content (no secrets, no personal files, size report)
- Manual “dev build” run that produces a temporary artifact, not a Release
- A short “How to install” section for friends

**Out of scope**

- Code signing, installer (`.msi`/`.exe` setup), auto-update (the app is for own use; consistent with M9)
- macOS/Linux builds
- Google Drive upload (can be added later as an extra step if the repo must stay private)

## 2. Decisions

| Topic | Decision |
| --- | --- |
| Hosting | GitHub Releases (free, stable links, no extra account) |
| Runner | `windows-latest`, Python 3.11 x64 |
| Release trigger | Push of a tag matching `v*` |
| Dev build trigger | `workflow_dispatch` (manual button) only; no build on every commit |
| Version source of truth | The git tag (`v0.1.0` becomes `0.1.0`) |
| Pre-releases | A tag with a hyphen (`v0.2.0-rc1`) is marked *pre-release* |
| Asset name | `meeting-copilot-<version>-win64.zip` plus `meeting-copilot-<version>-win64.zip.sha256` |
| Whisper models | Never bundled; downloaded on first start (as in M9) |
| Secrets | Never bundled; each user enters their own Deepgram and Anthropic keys in Settings |

## 3. Prerequisite: build script contract

The workflow calls the existing packaging script and must not contain build logic itself. Confirm or adjust the script so that:

1. It runs non-interactively: `python tools/build.py --version <x.y.z>` (use the real script name).
2. It exits with a non-zero code on any failure.
3. It writes the result to a known folder, e.g. `dist/meeting-copilot/` (PyInstaller `--onedir`).
4. It does **not** copy `.env`, `config.toml` with keys, `knowledge/`, `logs/`, session logs, or any `*.key` file into the output.
5. It writes the version to a file inside the package (e.g. `version.txt`, or a generated `src/copilot/_version.py` before PyInstaller runs) so the app can show it in the log and in Settings, and so bug reports from friends name the exact build.
6. Works from a clean checkout: no dependency on files that exist only on your machine (model cache, local venv, absolute paths).

If size reduction work (the separate size spec) changes the script, the workflow does not need to change as long as this contract holds.

## 4. Workflow behavior

### 4.1 Triggers and permissions

```yaml
on:
  push:
    tags: ["v*"]
  workflow_dispatch:

permissions:
  contents: write   # create the Release; nothing else

concurrency:
  group: release-${{ github.ref }}
  cancel-in-progress: false
```

### 4.2 Steps (single job `build`, `runs-on: windows-latest`)

1. **Checkout** (`actions/checkout`) with full history and tags (`fetch-depth: 0`); the secret scan and the version logic need them.
2. **Scan repository for secrets** (section 5.1): full git history, working tree and tracked-file denylist. Fails before anything is built.
3. **Set up Python 3.11** with pip cache keyed on the requirements file.
4. **Resolve version**
   - On a tag: strip the leading `v` from `GITHUB_REF_NAME`; validate it against `^v\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?$`; fail early if it does not match.
   - On a tag: fail unless the tagged commit is on `main` (`git merge-base --is-ancestor $GITHUB_SHA origin/main`), so a release never comes from a stray branch.
   - On a manual run: `<next patch>-dev.<N>+<short-sha>`, where N counts commits since the latest `v*` tag (`git describe --tags --long --match "v*"`); with no tag yet: `0.0.1-dev.<N>+<short-sha>`, N = total commits.
   - Export `VERSION` and `IS_PRERELEASE` to later steps.
5. **Install dependencies** from the pinned requirements file plus PyInstaller (pin its version).
6. **Run tests** (`pytest -q`); a failing test stops the release. Tests that need audio hardware or network must already be skipped or mocked.
7. **Build** with the packaging script and the resolved version.
8. **Zip** with PowerShell `Compress-Archive`, with the top-level folder `meeting-copilot-<version>/` inside the ZIP so unzipping does not scatter files. In the file name, `+` becomes `-`.
9. **Verify package** (sections 5 and 5.1) on the **extracted ZIP**, not on the build folder, so the checks see exactly what friends get.
10. **Checksum:** create the `.sha256` file with `Get-FileHash`.
11. **Upload artifact** (`actions/upload-artifact`, retention 14 days) for both tag and manual runs, so a failed publish can still be recovered.
12. **Publish Release** (tag runs only) with `softprops/action-gh-release`: attach ZIP and `.sha256`, `generate_release_notes: true`, `prerelease: ${{ env.IS_PRERELEASE }}`, body prefixed with the install notes from section 7.

Pin third-party actions to a major version (or commit SHA for `softprops/action-gh-release`).

## 5. Package verification (step 9)

A small script `tools/verify_package.py` (or inline PowerShell) that fails the job if any check fails:

| Check | Rule |
| --- | --- |
| No secrets | No file named `.env`, `*.pem`, `*.key`; scan text/config files for the patterns `sk-ant-` and a 40-hex Deepgram-style key |
| No personal data | No `knowledge/`, no `logs/`, no session JSONL files |
| No models | No `*.bin` / `model.bin` from faster-whisper, no `huggingface` cache folder |
| Executable present | `meeting-copilot.exe` exists |
| Smoke test | Run `meeting-copilot.exe --version` (or `--self-check`); it must print the stamped version and exit 0 within 30 s. The self-check imports all modules and builds the config without opening audio devices or the UI |
| Size report | Print the unpacked and zipped size into the job summary (`$GITHUB_STEP_SUMMARY`); **warn** above 250 MB zipped, **fail** above 1.5 GB (GitHub’s asset limit is 2 GB) |

### 5.1 Secret scanning: repository and ZIP

No secret may reach the repository or the package. Two blocking scans cover both, and the Release step runs only if both pass.

| Scan | Runs | Checks | Fails when |
| --- | --- | --- | --- |
| Repository | Step 2, before anything is built | `gitleaks` over the full git history and the working tree, configured in `.gitleaks.toml`; plus `git ls-files` against a denylist | Any API key, token or private key in any commit; any tracked `.env`, `*.key`, `*.pem`, `knowledge/` or `logs/` path |
| ZIP | Step 9, on the extracted ZIP | `tools/verify_package.py`: file-name denylist, a `gitleaks` directory scan of every extracted file, custom patterns for `sk-ant-` and Deepgram-style keys | Any hit |

Rules:

- The build and verify steps run with no `ANTHROPIC_API_KEY` or `DEEPGRAM_API_KEY` in their environment. The only credential in the workflow is the automatic `GITHUB_TOKEN`, so a build script that reads `.env` finds nothing to embed.
- Both scans are needed: PyInstaller compresses the app’s source into the exe, which a file scan of the ZIP cannot read, while the repository scan covers that source.
- Before the workflow: `.gitignore` lists `.env`, `knowledge/`, `logs/` and `*.key`; a local `gitleaks` pre-commit hook checks staged files; GitHub secret scanning and push protection are switched on in repository settings where the plan offers them.
- A secret that was ever committed counts as leaked: revoke the key in the Deepgram or Anthropic console, remove it from history (`git filter-repo`), then rebuild. Deleting the file in a new commit is not enough.
- Both scans have a negative test in the acceptance list (section 9).

If the app has no `--version` / `--self-check` flag yet, adding it is part of this task (tiny: parse the flag in `__main__.py`, print version, exit before starting any component).

## 6. Release flow for you

```
git checkout main && git pull
git tag v0.1.0
git push origin v0.1.0
```

- Watch the run in the **Actions** tab; the Release appears at `/releases` when it is green.
- Bad release: delete the Release and the tag (`git push --delete origin v0.1.0`), fix, tag again. Never re-use a tag silently for different content once friends downloaded it; bump the patch version instead.
- Dev build: **Actions → Build package → Run workflow**; download the ZIP from the run page (kept 14 days, requires GitHub login).

### 6.1 Ways to start a packaging run

| Way | How | Result | Version in the app | Download |
| --- | --- | --- | --- | --- |
| Release | `git tag v0.1.1`, then `git push origin v0.1.1` (creating a Release with a new tag in the GitHub web UI starts the same run) | Release with ZIP, checksum, notes | `0.1.1` | Releases page, permanent |
| Pre-release | A tag with a suffix, e.g. `v0.1.1-rc1` | Release marked pre-release | `0.1.1-rc1` | Releases page, permanent |
| Working build | Actions → Build package → Run workflow, choose a branch; or `gh workflow run release.yml --ref my-branch` | Artifact only, no Release | `0.1.1-dev.5+1a2b3c4` | Run page → Artifacts, kept 14 days, GitHub login required |

The Run workflow button appears only after `release.yml` exists on the default branch. Follow a run with `gh run watch`; fetch a release from the terminal with `gh release download v0.1.1`.

### 6.2 Release and working versions: how they match

Every version string is derived from a git tag, and the same string names the build everywhere:

| Commit | Build type | Version string | ZIP name |
| --- | --- | --- | --- |
| Tag `v0.1.0` on `main` | Release | `0.1.0` | `meeting-copilot-0.1.0-win64.zip` |
| 5 commits after `v0.1.0`, manual run | Working | `0.1.1-dev.5+1a2b3c4` | `meeting-copilot-0.1.1-dev.5-1a2b3c4-win64.zip` |
| Tag `v0.1.1-rc1` | Pre-release | `0.1.1-rc1` | `meeting-copilot-0.1.1-rc1-win64.zip` |
| Tag `v0.1.1` on `main` | Release | `0.1.1` | `meeting-copilot-0.1.1-win64.zip` |

Rules:

- The version string is identical in the tag, the Release title, the ZIP name (`+` becomes `-` in file names), `meeting-copilot.exe --version`, `version.txt` and the app log. A bug report that quotes the version identifies one exact commit.
- A working version sorts correctly: `0.1.1-dev.5` is newer than `0.1.0` and older than the next release.
- A release is always rebuilt from its tag; a working-build ZIP is never renamed into a release. To promote a tested working build, tag the exact commit it was built from (`git tag v0.1.1 1a2b3c4`). The code is identical; only the version string changes.
- Tags are never moved or reused. A bad release is fixed with a new patch version (`v0.1.2`), and the broken Release is deleted or marked as broken in its notes.
- The exe’s Windows file properties need a numeric version, so the build script writes `0.1.1.0` there and keeps the full string in `version.txt`.

Release routine:

1. Run a working build from `main`.
2. Test it in a real call.
3. Tag that commit.
4. When the run is green, run `--version` on the downloaded ZIP and check it equals the tag.
5. Send friends the Releases link, never working-build ZIPs.

## 7. Friend-facing install notes (Release body and README)

1. Download `meeting-copilot-<version>-win64.zip`, unzip anywhere (not inside `Program Files`).
2. Run `meeting-copilot.exe`.
3. Windows SmartScreen may warn because the app is unsigned: **More info → Run anyway**.
4. On first start the app downloads the Whisper model (needs internet, a few hundred MB).
5. Open Settings and enter your own Deepgram and Anthropic API keys. Keys are stored on your PC only.
6. Audio of the other side goes to Deepgram and text to Anthropic; get consent from participants and follow the rules of your meeting platform and employer.
7. Optional: verify the download with the `.sha256` file.

## 8. Repository visibility (decision needed)

| Option | Effect |
| --- | --- |
| Private repo (default) | Friends must be added as collaborators and be logged in to GitHub to download |
| Public repo | Anyone can download; source and history are public, so check history for leaked keys and personal files first |
| Separate public `meeting-copilot-releases` repo | Source stays private; the workflow pushes the ZIP there using a fine-grained token stored as a repository secret (`RELEASES_TOKEN`) |

The spec assumes the first option unless you choose otherwise; the third needs one extra input (`repository:` and `token:` on the release step).

## 9. Acceptance criteria

- [ ] Pushing `v0.1.0` creates a Release containing the ZIP, the checksum, and generated notes, with no manual steps.
- [ ] Unzipping on a clean Windows 10 and a Windows 11 machine and running the exe starts the app and shows version `0.1.0`.
- [ ] The ZIP contains no `.env`, keys, `knowledge/`, logs, or Whisper models; a deliberate negative test (temporarily add a fake `.env` to the build output) makes the ZIP scan fail the job.
- [ ] A test commit containing a dummy key (`sk-ant-` plus random characters) on a branch makes the repository scan fail at step 2, before any build step starts.
- [ ] The workflow file references no secret other than `GITHUB_TOKEN`, and the build and verify steps see no API key in their environment.
- [ ] A tag like `v0.2.0-rc1` is published as a pre-release.
- [ ] A malformed tag (`vfoo`) and a tag on a commit outside `main` both fail at step 4 before building.
- [ ] A failing unit test stops the workflow before any Release is created.
- [ ] A manual run produces a downloadable artifact and no Release; its version has the form `<next patch>-dev.<N>+<sha>` and equals the output of `--version` on the extracted ZIP.
- [ ] Job summary shows version, zipped size, unpacked size, and SHA-256.
- [ ] Typical run time is under 15 minutes (pip and PyInstaller caches help).

## 10. Implementation order

1. Add `--version` / `--self-check` and version stamping to the app and the build script.
2. Add `tools/verify_package.py` and run it locally on the current package.
3. Add `release.yml` with manual trigger only; run it and fix runner-specific problems (paths, wheels for `PyAudioWPatch` and `webrtcvad-wheels` on Python 3.11).
4. Enable the tag trigger and the Release step; publish `v0.1.0-rc1` as a pre-release test.
5. Add the install notes to the README and the Release body; publish `v0.1.0`.

## 11. Risks

| Risk | Mitigation |
| --- | --- |
| A secret or personal file ends up in a ZIP | Verification step fails the job; `.gitignore` and the build script exclude them; rotate keys if it ever happens |
| Runner build differs from your PC | Pinned requirements and Python 3.11; the smoke test runs on the runner |
| Antivirus or SmartScreen false positives | `--onedir` build, documented “Run anyway”, checksum published |
| Package too large for comfortable sharing | Warning threshold in the size report; handled by the separate size-reduction spec |
| Friends run an old version | Version shown in the app and logs; release notes list changes |
