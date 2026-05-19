# Native Desktop QA Agent Guide

This guide is for agents or app developers adding Native Desktop QA Recorder to a macOS app.

## When To Use It

Use this recorder when a QA issue depends on the real desktop:

- menu bar app state
- floating overlays or approval bars
- microphone and speaker routing
- Gemini Live or voice assistant audio
- native screenshots and visual context
- text insertion into other apps
- focus changes between Chrome, desktop apps, and system UI

For browser-only apps, the sibling `voice-app-qa-recorder` may be lighter. For desktop workflows, prefer this recorder.

## Start The Service

```bash
PYTHONPATH=packages python3 packages/native_desktop_qa/server.py
```

Default endpoint:

```text
http://127.0.0.1:5485
```

Environment variables:

- `NATIVE_DESKTOP_QA_PORT` - service port, default `5485`.
- `NATIVE_DESKTOP_QA_RECORDINGS_DIR` - override recording bundle directory.
- `NATIVE_DESKTOP_QA_APP_NAME` - default app name for manifests.
- `NATIVE_DESKTOP_QA_FLOW_NAME` - default flow name for manifests.
- `NATIVE_DESKTOP_QA_MICROPHONE` - preferred microphone substring.
- `LOCAL_INFERENCE_TRANSCRIBE_URL` - transcription endpoint, default `http://127.0.0.1:8765/v1/audio/transcriptions`.

## Session Lifecycle

Start:

```http
POST /sessions/start
content-type: application/json

{
  "appName": "Desktop Assistant",
  "flowName": "draft-approval",
  "tester": "manual-qa"
}
```

Log app events while the session is active:

```http
POST /sessions/events
content-type: application/json

{
  "type": "input_transcript",
  "detail": "Can you draft a reply for the focused field?",
  "created_at": "2026-05-19T12:00:00Z"
}
```

Stop:

```http
POST /sessions/stop
```

The stop response returns the review path.

## Recommended Event Taxonomy

Log visible app activity, not private hidden reasoning.

Useful event types:

- `input_transcript` - what the user said or typed.
- `output_transcript` - assistant text chunks or final spoken content.
- `tool_call` - a tool the assistant asked to use.
- `tool_result` - the result of that tool.
- `approval_pending` - draft is visible and waiting for approval.
- `approval_inserted` - approved draft was inserted.
- `approval_rejected` - user rejected the draft.
- `audio_started` - mic or assistant audio started.
- `live_starting`, `live_ready`, `live_stopped` - voice session lifecycle.
- `error`, `audio_error`, `live_error` - user-visible failures.

Use `payload` for structured metadata, but keep it sanitized. The recorder redacts keys that look like secrets, tokens, cookies, or API keys.

## Review Method

Agents should treat these files as the most reliable review inputs:

1. `review.md`
2. `app_transcript.md`
3. `app_timeline.md`
4. `stills/`
5. `frames/`
6. `user_transcript.txt`
7. `system_transcript.txt`
8. `events.jsonl`

The app event transcript is usually the canonical conversation transcript because raw audio transcription can include crosstalk, echo, or environmental noise. Raw audio transcripts are still valuable for spotting capture bugs and user frustration.

## Privacy Boundary

This tool records the desktop. Keep defaults local and make recording state visible in the app under test.

Do not commit:

- recording bundles
- screenshots with private information
- API keys
- auth tokens
- customer data
- raw desktop recordings unless intentionally shared for debugging

## Integration Checklist

- Start the QA recorder before a manual test.
- Log app transcript events as they happen.
- Log tool calls and tool results with enough detail to reconstruct state.
- Stop the recorder at the end of the test.
- Share `review.md` first, then only selected images/audio clips if needed.
