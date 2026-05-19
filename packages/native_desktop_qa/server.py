from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

from flask import Flask, Response, jsonify, request, send_file

try:
    from flask_cors import CORS
except Exception:  # pragma: no cover - optional local dev dependency
    CORS = None

from native_desktop_qa import NativeDesktopQARecorder, safe_payload


def env_path(name: str) -> Path | None:
    value = os.getenv(name, "").strip()
    return Path(value).expanduser() if value else None


recordings_root = env_path("NATIVE_DESKTOP_QA_RECORDINGS_DIR")
recorder = NativeDesktopQARecorder(
    app_name=os.getenv("NATIVE_DESKTOP_QA_APP_NAME", "Native Desktop QA"),
    flow_name=os.getenv("NATIVE_DESKTOP_QA_FLOW_NAME", "native-desktop"),
    tester=os.getenv("NATIVE_DESKTOP_QA_TESTER", "native-desktop"),
    recordings_root=recordings_root,
    preferred_microphone=os.getenv("NATIVE_DESKTOP_QA_MICROPHONE", ""),
    transcribe_url=os.getenv("LOCAL_INFERENCE_TRANSCRIBE_URL"),
)

app = Flask(__name__)
if CORS:
    CORS(app)


def read_json_body() -> Dict[str, Any]:
    if not request.data:
        return {}
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def load_manifest(session_dir: Path) -> Dict[str, Any]:
    return json.loads((session_dir / "manifest.json").read_text())


def session_dirs() -> list[Path]:
    root = recorder.recordings_root
    if not root.exists():
        return []
    return sorted(
        [path.parent for path in root.glob("qa_*/manifest.json")],
        key=lambda path: (path / "manifest.json").stat().st_mtime,
        reverse=True,
    )


def find_session(session_id: str) -> Path:
    candidate = recorder.recordings_root / session_id
    if not candidate.exists() or not (candidate / "manifest.json").exists():
        raise FileNotFoundError(session_id)
    return candidate


@app.get("/health")
def health() -> Response:
    return jsonify({"ok": True, "service": "native-desktop-qa-recorder"})


@app.get("/state")
def state() -> Response:
    return jsonify(recorder.status())


@app.get("/sessions")
def sessions() -> Response:
    items = []
    for session_dir in session_dirs():
        try:
            manifest = load_manifest(session_dir)
            items.append(
                {
                    "id": manifest.get("id"),
                    "appName": manifest.get("appName"),
                    "flowName": manifest.get("flowName"),
                    "createdAt": manifest.get("createdAt"),
                    "finishedAt": manifest.get("finishedAt"),
                    "directory": str(session_dir),
                    "reviewPath": str(session_dir / "review.md"),
                }
            )
        except Exception:
            continue
    return jsonify({"ok": True, "sessions": items})


@app.get("/sessions/latest")
def latest_session() -> Response:
    return jsonify({"ok": True, "latest": recorder.latest_session()})


@app.post("/sessions/start")
def start_session() -> Response:
    try:
        return jsonify(recorder.start(read_json_body()))
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.post("/sessions/stop")
def stop_session() -> Response:
    try:
        return jsonify(recorder.stop())
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.post("/sessions/events")
def log_event() -> Response:
    body = read_json_body()
    wrapper_type = str(body.pop("wrapperType", "app.qa.event"))
    event_type = str(body.get("type") or body.get("eventType") or "app_event")
    if body.get("detail") is not None or body.get("title") is not None or event_type in {
        "input_transcript",
        "output_transcript",
        "tool_call",
        "tool_result",
        "approval_pending",
        "approval_inserted",
        "approval_rejected",
        "error",
    }:
        recorder.log_app_event(body, wrapper_type=wrapper_type)
    else:
        recorder.log_manual_event(event_type, safe_payload(body.get("payload") or body))
    return jsonify({"ok": True})


@app.get("/sessions/<session_id>/manifest")
def get_manifest(session_id: str) -> Response:
    try:
        return jsonify({"ok": True, "manifest": load_manifest(find_session(session_id))})
    except FileNotFoundError:
        return jsonify({"ok": False, "error": "Session not found."}), 404


@app.get("/sessions/<session_id>/events")
def get_events(session_id: str) -> Response:
    try:
        session_dir = find_session(session_id)
        events_path = session_dir / "events.jsonl"
        if not events_path.exists():
            return jsonify({"ok": True, "events": []})
        return send_file(events_path, mimetype="application/x-ndjson")
    except FileNotFoundError:
        return jsonify({"ok": False, "error": "Session not found."}), 404


@app.get("/sessions/<session_id>/review")
def get_review(session_id: str) -> Response:
    try:
        review_path = find_session(session_id) / "review.md"
        if not review_path.exists():
            return jsonify({"ok": False, "error": "Review not found."}), 404
        return send_file(review_path, mimetype="text/markdown")
    except FileNotFoundError:
        return jsonify({"ok": False, "error": "Session not found."}), 404


@app.post("/sessions/<session_id>/review")
def rebuild_review(session_id: str) -> Response:
    try:
        return jsonify({"ok": True, "review": recorder.rebuild_review(find_session(session_id))})
    except FileNotFoundError:
        return jsonify({"ok": False, "error": "Session not found."}), 404
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


if __name__ == "__main__":
    port = int(os.getenv("NATIVE_DESKTOP_QA_PORT", "5485"))
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
