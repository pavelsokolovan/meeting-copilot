# Meeting Copilot Testing

## Automated

Run the hardware-independent suite:

```powershell
python -m pytest -q
```

The suite uses fakes and injected clocks; it does not require network access,
audio devices or real models.

## Windows call soak

Run a 60-minute call once with Deepgram and once with local Whisper. Record
CPU, RSS, thread count and dropped loopback blocks.

```powershell
python tools/soak.py --pid <meeting-copilot-pid> --seconds 3600 --output soak.csv
```

## Audio recovery

- Unplug and replug headphones during listening.
- Change the default Windows output device.
- Verify listening resumes without pressing Start.

## Network fallback

Disconnect the network for two minutes with Deepgram in `auto` mode.
Verify transcription continues with local Whisper and the UI banner is clear.

## LLM recovery

Use an invalid Anthropic key and verify transcription continues while a clear
recoverable message is shown.

## Latency

Collect at least 20 answers per tested group, then report p50/p95:

```powershell
python tools/latency_report.py "C:\path\to\sessions\*.metrics.jsonl"
```

A missed latency target is recorded with the slowest stage; it does not block
hardening code.
