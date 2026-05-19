# native_desktop_qa

Python package for the native macOS desktop QA recorder.

## Components

- `native_desktop_qa.py` - recorder engine.
- `server.py` - local REST API wrapper.
- `review.py` - CLI review rebuild helper.
- `swift/native_qa_voice_capture.swift` - native AVAudioEngine capture for voice-processed microphone audio.

## Run

```bash
PYTHONPATH=packages python3 packages/native_desktop_qa/server.py
```

## Use In Python

```python
from pathlib import Path

from native_desktop_qa import NativeDesktopQARecorder

recorder = NativeDesktopQARecorder(
    app_name="My App",
    flow_name="desktop-test",
    recordings_root=Path("qa-recordings"),
)

session = recorder.start()
recorder.log_app_event({"type": "input_transcript", "detail": "Hello"})
review = recorder.stop()
```

The recorder is designed for manual and agent-assisted QA, not unattended production telemetry.
