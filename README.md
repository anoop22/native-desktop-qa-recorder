# Native Desktop QA Recorder

A reusable local QA harness for macOS desktop apps. It records a real desktop session as synchronized artifacts: screen video with cursor and clicks, microphone audio, system audio when BlackHole is available, native voice-processed microphone audio, timestamped app events, still frames, extracted screenshots, transcripts, and a generated `review.md`.

This is the native desktop companion to the browser-focused [voice-app-qa-recorder](https://github.com/anoop22/voice-app-qa-recorder). Use it when the bug only appears in a real macOS workflow: menu bar apps, floating overlays, microphone routing, Gemini Live conversations, text insertion approvals, desktop screenshots, focus changes, and assistant state that does not show up in a browser tab recording.

## Contents

```text
packages/native_desktop_qa/
  native_desktop_qa.py
  server.py
  review.py
  swift/native_qa_voice_capture.swift

docs/NATIVE_DESKTOP_QA_AGENT_GUIDE.md
examples/python/basic_client.py
scripts/toggle_native_desktop_qa.command
```

## Quick Start

Install runtime dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Start the local recorder service:

```bash
npm run qa-recorder
```

The service listens on `http://127.0.0.1:5485` and writes session bundles under:

```text
~/Library/Application Support/NativeDesktopQARecorder/recordings/
```

Start and stop a recording from any app:

```bash
curl -X POST http://127.0.0.1:5485/sessions/start \
  -H 'content-type: application/json' \
  -d '{"appName":"My App","flowName":"desktop-smoke"}'

curl -X POST http://127.0.0.1:5485/sessions/events \
  -H 'content-type: application/json' \
  -d '{"type":"input_transcript","detail":"User asked a question."}'

curl -X POST http://127.0.0.1:5485/sessions/stop
```

You can also run:

```bash
python3 examples/python/basic_client.py
```

## Review A Session

```bash
npm run qa-review -- "$HOME/Library/Application Support/NativeDesktopQARecorder/recordings/<session-id>"
```

Each session produces:

- `recording.mp4` - full desktop recording with cursor and clicks.
- `native_qa_voice_16000.pcm` - native voice-processed microphone capture.
- `voice_processed_user_audio.wav` - converted voice-processed mic audio.
- `audio.wav`, `user_audio.wav`, `system_audio.wav` - extracted tracks when available.
- `frames/` and `stills/` - visual review artifacts.
- `events.jsonl` - timestamped app and recorder events.
- `app_transcript.md` and `app_timeline.md` - canonical app event review when the app logs transcripts/tool calls.
- `review.md` - consolidated QA review.

If Local Inference Hub is running at `127.0.0.1:8765`, the recorder uses it to transcribe audio. Otherwise audio files are still saved for manual or later transcription.

## Local HTTP API

- `GET /health`
- `GET /state`
- `GET /sessions`
- `GET /sessions/latest`
- `POST /sessions/start`
- `POST /sessions/stop`
- `POST /sessions/events`
- `GET /sessions/:id/manifest`
- `GET /sessions/:id/events`
- `GET /sessions/:id/review`
- `POST /sessions/:id/review`

## Integration Guide

For the agent-facing technical guide, see:

[docs/NATIVE_DESKTOP_QA_AGENT_GUIDE.md](docs/NATIVE_DESKTOP_QA_AGENT_GUIDE.md)

That guide explains how to integrate the recorder into another desktop app, which event taxonomy to use, how to review sessions, and what privacy boundaries to keep.

## Notes

- macOS only for v1.
- Requires `ffmpeg` and, for native voice-processed mic capture, `swiftc` or Xcode command line tools.
- `pyaudio` is optional; when installed, the recorder can prefer the current macOS default input device more accurately.
- System audio capture is best when BlackHole or a similar virtual audio device is installed.
- The recorder is local-first and development-oriented.
- Do not log secrets, API keys, auth tokens, full cookies, or private customer data.
- Keep recording bundles out of commits unless a recording is intentionally being shared as a debugging artifact.
- Released under the MIT License.
