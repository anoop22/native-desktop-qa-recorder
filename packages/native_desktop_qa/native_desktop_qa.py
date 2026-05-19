from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import requests

try:
    import pyaudio
except Exception:  # pragma: no cover - optional runtime dependency
    pyaudio = None


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def safe_payload(value: Any, depth: int = 0) -> Any:
    if depth > 8:
        return "[depth-limit]"
    if isinstance(value, str):
        if value.startswith("data:") or len(value) > 1400:
            return f"{value[:260]}...[truncated {len(value)} chars]"
        return value
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, list):
        return [safe_payload(item, depth + 1) for item in value[:50]]
    if isinstance(value, dict):
        output: Dict[str, Any] = {}
        for key, item in value.items():
            if re.search(r"api[_-]?key|token|secret|cookie|authorization", str(key), re.I):
                output[str(key)] = "[redacted]"
            else:
                output[str(key)] = safe_payload(item, depth + 1)
        return output
    return str(value)


PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_APP_SUPPORT = Path.home() / "Library" / "Application Support" / "NativeDesktopQARecorder"
APP_SUPPORT = Path(os.getenv("NATIVE_DESKTOP_QA_APP_SUPPORT", str(DEFAULT_APP_SUPPORT)))
BIN_DIR = APP_SUPPORT / "bin"
QA_VOICE_SOURCE_PATH = PACKAGE_DIR / "swift" / "native_qa_voice_capture.swift"
QA_VOICE_BIN_PATH = BIN_DIR / "native_qa_voice_capture"
APP_EVENT_WRAPPER_TYPES = {
    "app.qa.event",
    "app.desktop_qa.event",
    "app.liveassist.event",
}


class NativeDesktopQARecorder:
    def __init__(
        self,
        *,
        app_name: str = "Native Desktop QA",
        flow_name: str = "native-desktop",
        tester: str = "native-desktop",
        recordings_root: Optional[Path] = None,
        preferred_microphone: str = "",
        transcribe_url: Optional[str] = None,
    ) -> None:
        self.app_name = app_name
        self.flow_name = flow_name
        self.tester = tester
        self.recordings_root = recordings_root or (APP_SUPPORT / "recordings")
        self.preferred_microphone = preferred_microphone
        self.transcribe_url = transcribe_url or os.getenv(
            "LOCAL_INFERENCE_TRANSCRIBE_URL",
            "http://127.0.0.1:8765/v1/audio/transcriptions",
        )
        self._lock = threading.Lock()
        self._process: Optional[subprocess.Popen[Any]] = None
        self._voice_process: Optional[subprocess.Popen[str]] = None
        self._session: Optional[Dict[str, Any]] = None

    def status(self) -> Dict[str, Any]:
        with self._lock:
            session = dict(self._session or {})
            process = self._process
        recording = bool(process and process.poll() is None)
        if process and not recording and session.get("status") == "recording":
            session["status"] = "stopped"
        return {
            "ok": True,
            "recording": recording,
            "session": session or None,
            "latest": self.latest_session(),
            "ffmpeg": shutil.which("ffmpeg") or "",
        }

    def latest_session(self) -> Optional[Dict[str, Any]]:
        root = self.recordings_root
        if not root.exists():
            return None
        manifests = sorted(root.glob("qa_*/manifest.json"), key=lambda path: path.stat().st_mtime, reverse=True)
        for manifest_path in manifests:
            try:
                manifest = json.loads(manifest_path.read_text())
                return {
                    "id": manifest.get("id"),
                    "appName": manifest.get("appName"),
                    "flowName": manifest.get("flowName"),
                    "directory": str(manifest_path.parent),
                    "createdAt": manifest.get("createdAt"),
                    "finishedAt": manifest.get("finishedAt"),
                    "reviewPath": str(manifest_path.parent / "review.md"),
                }
            except Exception:
                continue
        return None

    def start(self, metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("ffmpeg was not found; native desktop QA cannot record without it.")
        with self._lock:
            if self._process and self._process.poll() is None and self._session:
                return {"ok": True, "already_recording": True, "session": dict(self._session)}

            session_id = f"qa_{datetime.now().strftime('%Y%m%d%H%M%S')}_{secrets.token_hex(4)}"
            session_dir = self.recordings_root / session_id
            session_dir.mkdir(parents=True, exist_ok=False)
            (session_dir / "frames").mkdir(exist_ok=True)
            (session_dir / "stills").mkdir(exist_ok=True)

            metadata_payload = dict(metadata or {})
            app_name = str(metadata_payload.pop("appName", self.app_name))
            flow_name = str(metadata_payload.pop("flowName", self.flow_name))
            tester = str(metadata_payload.pop("tester", self.tester))
            video_index, mic_audio_index, system_audio_index, devices = self._choose_devices()
            manifest = {
                "id": session_id,
                "createdAt": utc_now(),
                "finishedAt": None,
                "appName": app_name,
                "flowName": flow_name,
                "tester": tester,
                "metadata": {
                    **metadata_payload,
                    "captureEngine": "ffmpeg-avfoundation",
                    "videoDevice": video_index,
                    "microphoneDevice": mic_audio_index,
                    "systemAudioDevice": system_audio_index,
                    "devices": devices,
                },
                "requestedCapture": {
                    "screen": True,
                    "microphone": mic_audio_index is not None,
                    "systemAudio": system_audio_index is not None,
                },
                "chunks": [],
                "stills": [],
                "files": {
                    "events": "events.jsonl",
                    "recording": "recording.mp4",
                    "appTranscript": None,
                    "appTimeline": None,
                    "audio": None,
                    "userAudio": None,
                    "voiceProcessedUserAudio": None,
                    "systemAudio": None,
                    "transcript": None,
                    "userTranscript": None,
                    "voiceProcessedUserTranscript": None,
                    "systemTranscript": None,
                    "review": None,
                },
            }
            self._write_manifest(session_dir, manifest)
            (session_dir / "events.jsonl").write_text("")
            self._append_event(session_dir, "qa.session.started", {"metadata": manifest["metadata"]})
            voice_process = self._start_native_voice_capture(session_dir)

            input_spec = str(video_index) if mic_audio_index is None else f"{video_index}:{mic_audio_index}"
            log_path = session_dir / "ffmpeg.log"
            command = [
                ffmpeg,
                "-hide_banner",
                "-y",
                "-thread_queue_size",
                "1024",
                "-f",
                "avfoundation",
                "-capture_cursor",
                "1",
                "-capture_mouse_clicks",
                "1",
                "-framerate",
                "15",
                "-pixel_format",
                "uyvy422",
                "-i",
                input_spec,
            ]
            if system_audio_index is not None:
                command += [
                    "-thread_queue_size",
                    "1024",
                    "-f",
                    "avfoundation",
                    "-i",
                    f":{system_audio_index}",
                ]
            command += [
                "-map",
                "0:v:0",
            ]
            audio_track_index = 0
            if mic_audio_index is not None:
                command += [
                    "-map",
                    "0:a:0",
                    f"-metadata:s:a:{audio_track_index}",
                    "title=Microphone",
                ]
                audio_track_index += 1
            if system_audio_index is not None:
                system_input = "1:a:0" if mic_audio_index is not None else "1:a:0"
                command += [
                    "-map",
                    system_input,
                    f"-metadata:s:a:{audio_track_index}",
                    "title=System Audio",
                ]
                audio_track_index += 1
            command += [
                "-vf",
                "fps=15",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
            ]
            if audio_track_index:
                command += ["-c:a", "aac", "-b:a", "96k"]
            else:
                command += ["-an"]
            command.append(str(session_dir / "recording.mp4"))

            log = log_path.open("ab")
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=log,
                cwd=str(session_dir),
                start_new_session=True,
            )
            self._process = process
            self._voice_process = voice_process
            self._session = {
                "id": session_id,
                "directory": str(session_dir),
                "status": "recording",
                "startedAt": manifest["createdAt"],
                "reviewPath": "",
                "recordingPath": str(session_dir / "recording.mp4"),
            }
            return {"ok": True, "session": dict(self._session)}

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            process = self._process
            voice_process = self._voice_process
            session = dict(self._session or {})
        if not session:
            return {"ok": True, "message": "No native desktop QA session is active.", "session": None}

        session_dir = Path(session["directory"])
        self._append_event(session_dir, "qa.session.stopping", {})
        if process and process.poll() is None:
            try:
                if process.stdin:
                    process.stdin.write(b"q\n")
                    process.stdin.flush()
                process.wait(timeout=6)
            except Exception:
                process.terminate()
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    process.kill()
        self._stop_native_voice_capture(voice_process, session_dir)
        review = self._finalize(session_dir)
        with self._lock:
            if self._session:
                self._session.update({
                    "status": "ready",
                    "finishedAt": review.get("finishedAt"),
                    "reviewPath": review.get("reviewPath", ""),
                    "recordingPath": review.get("recordingPath", ""),
                })
            self._process = None
            self._voice_process = None
            session = dict(self._session or {})
        return {"ok": True, "session": session, "review": review}

    def rebuild_review(self, session_dir: Path) -> Dict[str, Any]:
        return self._finalize(Path(session_dir))

    def log_app_event(self, event: Dict[str, Any], wrapper_type: str = "app.qa.event") -> None:
        with self._lock:
            process = self._process
            session = dict(self._session or {})
        if not process or process.poll() is not None or not session:
            return
        event_wrapper_type = wrapper_type if wrapper_type in APP_EVENT_WRAPPER_TYPES else "app.qa.event"
        self._append_event(
            Path(session["directory"]),
            event_wrapper_type,
            {
                "type": event.get("type"),
                "title": event.get("title"),
                "detail": event.get("detail"),
                "created_at": event.get("created_at"),
                "session_id": event.get("session_id"),
                "payload": safe_payload(event.get("payload") or {}),
            },
        )

    def log_liveassist_event(self, event: Dict[str, Any]) -> None:
        self.log_app_event(event, wrapper_type="app.liveassist.event")

    def log_manual_event(self, event_type: str, payload: Dict[str, Any]) -> None:
        with self._lock:
            session = dict(self._session or {})
        if session:
            self._append_event(Path(session["directory"]), event_type, safe_payload(payload))

    def _build_native_voice_capture_if_needed(self) -> Optional[Path]:
        if not QA_VOICE_SOURCE_PATH.exists():
            return None
        BIN_DIR.mkdir(parents=True, exist_ok=True)
        needs_build = (
            not QA_VOICE_BIN_PATH.exists()
            or QA_VOICE_SOURCE_PATH.stat().st_mtime > QA_VOICE_BIN_PATH.stat().st_mtime
        )
        if not needs_build:
            return QA_VOICE_BIN_PATH
        swiftc = shutil.which("swiftc") or shutil.which("xcrun")
        if not swiftc:
            return None
        command = [swiftc, str(QA_VOICE_SOURCE_PATH), "-o", str(QA_VOICE_BIN_PATH)]
        if Path(swiftc).name == "xcrun":
            command = [swiftc, "swiftc", str(QA_VOICE_SOURCE_PATH), "-o", str(QA_VOICE_BIN_PATH)]
        result = subprocess.run(command, cwd=str(PACKAGE_DIR), text=True, capture_output=True, timeout=90)
        if result.returncode != 0:
            raise RuntimeError((result.stderr or result.stdout or "Swift QA voice build failed").strip())
        return QA_VOICE_BIN_PATH

    def _start_native_voice_capture(self, session_dir: Path) -> Optional[subprocess.Popen[str]]:
        try:
            binary = self._build_native_voice_capture_if_needed()
            if not binary:
                self._append_event(session_dir, "qa.voice_capture.unavailable", {"reason": "Swift compiler or source missing"})
                return None
            process = subprocess.Popen(
                [str(binary)],
                cwd=str(PACKAGE_DIR),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            threading.Thread(target=self._read_voice_capture_stdout, args=(process, session_dir), daemon=True).start()
            threading.Thread(target=self._read_voice_capture_stderr, args=(process, session_dir), daemon=True).start()
            self._write_voice_capture_command(
                process,
                {
                    "type": "start",
                    "path": str(session_dir / "native_qa_voice_16000.pcm"),
                },
            )
            self._append_event(
                session_dir,
                "qa.voice_capture.start_requested",
                {"path": "native_qa_voice_16000.pcm"},
            )
            return process
        except Exception as exc:
            self._append_event(session_dir, "qa.voice_capture.failed", {"error": str(exc)})
            return None

    def _stop_native_voice_capture(self, process: Optional[subprocess.Popen[str]], session_dir: Path) -> None:
        if not process or process.poll() is not None:
            return
        try:
            self._write_voice_capture_command(process, {"type": "stop", "reason": "qa_finished"})
            time.sleep(0.25)
            self._write_voice_capture_command(process, {"type": "exit"})
            process.wait(timeout=4)
        except Exception as exc:
            self._append_event(session_dir, "qa.voice_capture.stop_failed", {"error": str(exc)})
            try:
                process.terminate()
                process.wait(timeout=2)
            except Exception:
                process.kill()

    def _write_voice_capture_command(self, process: subprocess.Popen[str], command: Dict[str, Any]) -> None:
        if process.stdin is None:
            raise RuntimeError("Native QA voice capture stdin is not available.")
        process.stdin.write(json.dumps(command, separators=(",", ":")) + "\n")
        process.stdin.flush()

    def _read_voice_capture_stdout(self, process: subprocess.Popen[str], session_dir: Path) -> None:
        if process.stdout is None:
            return
        for line in process.stdout:
            try:
                event = json.loads(line)
            except Exception:
                event = {"type": "qa_voice_output", "detail": line.strip()}
            event_type = str(event.get("type") or "qa_voice_event")
            if event_type == "qa_voice_level":
                continue
            self._append_event(session_dir, event_type, safe_payload(event))

    def _read_voice_capture_stderr(self, process: subprocess.Popen[str], session_dir: Path) -> None:
        if process.stderr is None:
            return
        for line in process.stderr:
            detail = line.strip()
            if detail:
                self._append_event(session_dir, "qa.voice_capture.stderr", {"detail": detail})

    def _choose_devices(self) -> tuple[int, Optional[int], Optional[int], Dict[str, Any]]:
        devices = self._list_avfoundation_devices()
        audio = devices.get("audio", [])
        preferred = (self.preferred_microphone or "").strip()
        default_input_name = self._default_input_name()
        mic_audio_index: Optional[int] = None
        system_audio_index: Optional[int] = None
        selected_mic_name = ""
        selected_mic_source = ""
        if preferred:
            for item in audio:
                if preferred.lower() in item["name"].lower():
                    mic_audio_index = item["index"]
                    selected_mic_name = item["name"]
                    selected_mic_source = "preferred"
                    break
        if mic_audio_index is None and default_input_name:
            for item in audio:
                if default_input_name.lower() in item["name"].lower() or item["name"].lower() in default_input_name.lower():
                    mic_audio_index = item["index"]
                    selected_mic_name = item["name"]
                    selected_mic_source = "system_default"
                    break
        if mic_audio_index is None:
            for item in audio:
                if "blackhole" not in item["name"].lower():
                    mic_audio_index = item["index"]
                    selected_mic_name = item["name"]
                    selected_mic_source = "fallback"
                    break
        for item in audio:
            if "blackhole" in item["name"].lower():
                system_audio_index = item["index"]
                break
        if system_audio_index == mic_audio_index:
            system_audio_index = None
        devices["selected"] = {
            "microphoneName": selected_mic_name,
            "microphoneSource": selected_mic_source,
            "preferredMicrophone": preferred,
            "systemDefaultInput": default_input_name,
        }
        return 0, mic_audio_index, system_audio_index, devices

    def _default_input_name(self) -> str:
        if pyaudio is None:
            return ""
        pa = pyaudio.PyAudio()
        try:
            info = pa.get_default_input_device_info()
            return str(info.get("name") or "")
        except Exception:
            return ""
        finally:
            pa.terminate()

    def _list_avfoundation_devices(self) -> Dict[str, Any]:
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            capture_output=True,
            text=True,
            timeout=8,
        )
        devices: Dict[str, Any] = {"video": [], "audio": []}
        section = ""
        for line in (result.stderr or result.stdout or "").splitlines():
            if "AVFoundation video devices" in line:
                section = "video"
                continue
            if "AVFoundation audio devices" in line:
                section = "audio"
                continue
            match = re.search(r"\[(\d+)\]\s+(.+)$", line)
            if match and section:
                devices[section].append({"index": int(match.group(1)), "name": match.group(2).strip()})
        return devices

    def _finalize(self, session_dir: Path) -> Dict[str, Any]:
        finished_at = utc_now()
        manifest = self._read_manifest(session_dir)
        manifest["finishedAt"] = finished_at
        recording_path = session_dir / "recording.mp4"

        frame_note = "No recording file found."
        if recording_path.exists():
            frame_note = self._extract_frames(recording_path, session_dir / "frames")
            first_still = session_dir / "stills" / "0000-session-start.jpg"
            end_still = session_dir / "stills" / "0001-session-end.jpg"
            self._extract_still(recording_path, first_still, "00:00:00.5")
            self._extract_still(recording_path, end_still, None)
            for label, path in [("session-start", first_still), ("session-end", end_still)]:
                if path.exists():
                    manifest["stills"].append({
                        "label": label,
                        "file": str(path.relative_to(session_dir)),
                        "bytes": path.stat().st_size,
                        "receivedAt": finished_at,
                    })

        audio_note = "No audio extracted."
        audio_path = session_dir / "audio.wav"
        user_audio_path = session_dir / "user_audio.wav"
        voice_user_audio_path = session_dir / "voice_processed_user_audio.wav"
        system_audio_path = session_dir / "system_audio.wav"
        if recording_path.exists():
            audio_note = self._extract_audio_assets(
                recording_path,
                audio_path,
                user_audio_path,
                system_audio_path,
            )
            if audio_path.exists():
                manifest["files"]["audio"] = "audio.wav"
            if user_audio_path.exists():
                manifest["files"]["userAudio"] = "user_audio.wav"
            voice_audio_note = self._extract_voice_processed_audio(
                session_dir / "native_qa_voice_16000.pcm",
                voice_user_audio_path,
            )
            if voice_user_audio_path.exists():
                manifest["files"]["voiceProcessedUserAudio"] = "voice_processed_user_audio.wav"
                audio_note = f"{audio_note} {voice_audio_note}"
            elif voice_audio_note:
                audio_note = f"{audio_note} {voice_audio_note}"
            if system_audio_path.exists():
                manifest["files"]["systemAudio"] = "system_audio.wav"

        transcript_note = "Transcript not available."
        transcript_text = ""
        if audio_path.exists():
            transcript_text, transcript_note = self._transcribe(audio_path)
            if transcript_text:
                (session_dir / "transcript.txt").write_text(transcript_text)
                (session_dir / "transcript.json").write_text(json.dumps({"text": transcript_text}, indent=2))
                manifest["files"]["transcript"] = "transcript.txt"

        user_transcript_note = ""
        user_transcript_text = ""
        user_transcript_audio_path = voice_user_audio_path if voice_user_audio_path.exists() else user_audio_path
        if user_transcript_audio_path.exists():
            user_transcript_text, user_transcript_note = self._transcribe(user_transcript_audio_path)
            if user_transcript_audio_path == voice_user_audio_path:
                user_transcript_note = f"{user_transcript_note} Source: native voice-processed mic."
            if user_transcript_text:
                (session_dir / "user_transcript.txt").write_text(user_transcript_text)
                (session_dir / "user_transcript.json").write_text(json.dumps({"text": user_transcript_text}, indent=2))
                manifest["files"]["userTranscript"] = "user_transcript.txt"
                if user_transcript_audio_path == voice_user_audio_path:
                    manifest["files"]["voiceProcessedUserTranscript"] = "user_transcript.txt"

        system_transcript_note = ""
        system_transcript_text = ""
        if system_audio_path.exists():
            system_transcript_text, system_transcript_note = self._transcribe(system_audio_path)
            if system_transcript_text:
                (session_dir / "system_transcript.txt").write_text(system_transcript_text)
                (session_dir / "system_transcript.json").write_text(json.dumps({"text": system_transcript_text}, indent=2))
                manifest["files"]["systemTranscript"] = "system_transcript.txt"

        events = self._read_events(session_dir)
        app_transcript_text, app_timeline_text, app_findings = self._build_app_review(events)
        if app_transcript_text:
            (session_dir / "app_transcript.md").write_text(app_transcript_text)
            (session_dir / "app_transcript.json").write_text(json.dumps({"markdown": app_transcript_text}, indent=2))
            manifest["files"]["appTranscript"] = "app_transcript.md"
        if app_timeline_text:
            (session_dir / "app_timeline.md").write_text(app_timeline_text)
            (session_dir / "app_timeline.json").write_text(json.dumps({"markdown": app_timeline_text}, indent=2))
            manifest["files"]["appTimeline"] = "app_timeline.md"

        self._append_event(session_dir, "qa.session.finished", {"finishedAt": finished_at})
        manifest["files"]["review"] = "review.md"
        self._write_manifest(session_dir, manifest)
        review_path = self._write_review(
            session_dir,
            manifest,
            frame_note=frame_note,
            audio_note=audio_note,
            transcript_note=transcript_note,
            transcript_text=transcript_text,
            user_transcript_note=user_transcript_note,
            user_transcript_text=user_transcript_text,
            system_transcript_note=system_transcript_note,
            system_transcript_text=system_transcript_text,
            app_transcript_text=app_transcript_text,
            app_timeline_text=app_timeline_text,
            app_findings=app_findings,
        )
        return {
            "finishedAt": finished_at,
            "directory": str(session_dir),
            "recordingPath": str(recording_path),
            "reviewPath": str(review_path),
            "frameNote": frame_note,
            "audioNote": audio_note,
            "transcriptNote": transcript_note,
        }

    def _extract_frames(self, recording_path: Path, frames_dir: Path) -> str:
        frames_dir.mkdir(exist_ok=True)
        result = subprocess.run(
            ["ffmpeg", "-y", "-i", str(recording_path), "-vf", "fps=1", str(frames_dir / "frame-%04d.jpg")],
            capture_output=True,
            text=True,
            timeout=120,
        )
        return "Extracted frames to frames/." if result.returncode == 0 else "ffmpeg could not extract frames."

    def _extract_still(self, recording_path: Path, output_path: Path, timestamp: Optional[str]) -> None:
        command = ["ffmpeg", "-y"]
        if timestamp:
            command += ["-ss", timestamp]
        else:
            command += ["-sseof", "-0.5"]
        command += ["-i", str(recording_path), "-frames:v", "1", str(output_path)]
        subprocess.run(command, capture_output=True, text=True, timeout=30)

    def _audio_stream_count(self, recording_path: Path) -> int:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a",
                "-show_entries",
                "stream=index",
                "-of",
                "csv=p=0",
                str(recording_path),
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if result.returncode != 0:
            return 0
        return len([line for line in result.stdout.splitlines() if line.strip()])

    def _qa_audio_filter(self) -> str:
        # Keep QA speech close to the captured mic signal. Parakeet handled the
        # raw stream better than the loudness-normalized copy in noisy sessions.
        return "aresample=async=1:first_pts=0"

    def _extract_voice_processed_audio(self, pcm_path: Path, wav_path: Path) -> str:
        if not pcm_path.exists() or pcm_path.stat().st_size <= 0:
            return "Native voice-processed QA mic was not available."
        result = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "s16le",
                "-ar",
                "16000",
                "-ac",
                "1",
                "-i",
                str(pcm_path),
                str(wav_path),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode == 0 and wav_path.exists():
            return "Extracted native voice-processed microphone audio to voice_processed_user_audio.wav."
        return "ffmpeg could not convert native voice-processed microphone audio."

    def _extract_audio_assets(
        self,
        recording_path: Path,
        audio_path: Path,
        user_audio_path: Path,
        system_audio_path: Path,
    ) -> str:
        audio_count = self._audio_stream_count(recording_path)
        if audio_count <= 0:
            return "No audio tracks found in recording."

        notes = []
        if audio_count == 1:
            result = subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(recording_path),
                    "-map",
                    "0:a:0",
                    "-vn",
                    "-af",
                    self._qa_audio_filter(),
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    str(audio_path),
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if result.returncode == 0 and audio_path.exists():
                shutil.copyfile(audio_path, user_audio_path)
                notes.append("Extracted microphone audio to audio.wav and user_audio.wav.")
            else:
                notes.append("ffmpeg could not extract microphone audio.")
            return " ".join(notes)

        result = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(recording_path),
                "-filter_complex",
                (
                    "".join(
                        f"[0:a:{idx}]aresample=async=1:first_pts=0[a{idx}];"
                        for idx in range(audio_count)
                    )
                    + "".join(f"[a{idx}]" for idx in range(audio_count))
                    + f"amix=inputs={audio_count}:duration=longest:normalize=0,"
                    + "aresample=async=1:first_pts=0[aout]"
                ),
                "-map",
                "[aout]",
                "-ac",
                "1",
                "-ar",
                "16000",
                str(audio_path),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        notes.append("Extracted mixed mic/system audio to audio.wav." if result.returncode == 0 and audio_path.exists() else "ffmpeg could not extract mixed audio.")

        result = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(recording_path),
                "-map",
                "0:a:0",
                "-vn",
                "-af",
                self._qa_audio_filter(),
                "-ac",
                "1",
                "-ar",
                "16000",
                str(user_audio_path),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        notes.append("Extracted microphone audio to user_audio.wav." if result.returncode == 0 and user_audio_path.exists() else "ffmpeg could not extract microphone audio.")

        result = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(recording_path),
                "-map",
                "0:a:1",
                "-vn",
                "-af",
                self._qa_audio_filter(),
                "-ac",
                "1",
                "-ar",
                "16000",
                str(system_audio_path),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        notes.append("Extracted system audio to system_audio.wav." if result.returncode == 0 and system_audio_path.exists() else "ffmpeg could not extract system audio.")
        return " ".join(notes)

    def _transcribe(self, audio_path: Path) -> tuple[str, str]:
        try:
            response = requests.post(
                self.transcribe_url,
                json={"audio_path": str(audio_path), "model": "parakeet-0.6b-v2"},
                timeout=300,
            )
            response.raise_for_status()
            data = response.json()
            text = data.get("text") or data.get("transcript") or ""
            model = data.get("model") or "local inference hub"
            text = str(text).strip()
            if not text:
                return "", f"Transcription returned empty text using {model}; audio was saved for manual review."
            return text, f"Wrote transcript.txt using {model}."
        except Exception as exc:
            return "", f"Transcription skipped or failed: {exc}"

    def _append_text_fragment(self, existing: str, fragment: str) -> str:
        if not fragment:
            return existing
        if (
            existing
            and not existing[-1].isspace()
            and not fragment[0].isspace()
            and existing[-1].isalnum()
            and fragment[0].isalnum()
        ):
            return existing + " " + fragment
        return existing + fragment

    def _normalize_transcript_text(self, text: str) -> str:
        text = re.sub(r"\s+", " ", text).strip()
        text = re.sub(r"([.!?])(?=[A-Za-z])", r"\1 ", text)
        text = re.sub(r"([,;:])(?=[A-Za-z])", r"\1 ", text)
        return text

    def _app_event(self, event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if event.get("type") not in APP_EVENT_WRAPPER_TYPES:
            return None
        payload = event.get("payload")
        return payload if isinstance(payload, dict) else None

    def _build_app_review(self, events: list[Dict[str, Any]]) -> tuple[str, str, list[str]]:
        transcript_lines: list[str] = []
        timeline_lines: list[str] = []
        findings: list[str] = []
        assistant_buffer = ""
        assistant_last_ts = ""
        tool_calls = 0
        screenshot_calls = 0
        approvals_pending = 0
        approvals_inserted = 0
        live_closed = 0

        def flush_assistant() -> None:
            nonlocal assistant_buffer, assistant_last_ts
            text = self._normalize_transcript_text(assistant_buffer)
            if text:
                transcript_lines.append(f"- {assistant_last_ts} **Assistant:** {text}")
            assistant_buffer = ""
            assistant_last_ts = ""

        for wrapper in events:
            app_event = self._app_event(wrapper)
            if not app_event:
                continue
            event_type = str(app_event.get("type") or "")
            timestamp = str(app_event.get("created_at") or wrapper.get("timestamp") or "")
            title = str(app_event.get("title") or event_type)
            detail = str(app_event.get("detail") or "")
            payload = app_event.get("payload") if isinstance(app_event.get("payload"), dict) else {}

            if event_type == "output_transcript":
                assistant_buffer = self._append_text_fragment(assistant_buffer, detail)
                assistant_last_ts = timestamp
                continue

            if event_type in {"output_audio_chunk", "session_resumption", "audio_level", "audio_socket"}:
                continue

            flush_assistant()
            if event_type == "input_transcript":
                transcript_lines.append(f"- {timestamp} **User:** {self._normalize_transcript_text(detail)}")
                continue

            if event_type == "tool_call":
                tool_calls += 1
                tool_name = str(payload.get("tool_name") or "")
                if tool_name == "capture_screen":
                    screenshot_calls += 1
                timeline_lines.append(f"- {timestamp} `{event_type}` {title}: {detail}")
                continue

            if event_type == "tool_result":
                tool_name = str(payload.get("tool_name") or "")
                response = payload.get("response") if isinstance(payload.get("response"), dict) else {}
                status = "failed" if response.get("error") else "completed"
                summary = ""
                if tool_name == "capture_screen":
                    screenshot = response.get("screenshot") if isinstance(response.get("screenshot"), dict) else {}
                    summary = str(screenshot.get("path") or "")
                elif tool_name:
                    summary = detail[:500]
                timeline_lines.append(f"- {timestamp} `tool_result` {tool_name or title} {status}. {summary}")
                continue

            if event_type == "approval_pending":
                approvals_pending += 1
                timeline_lines.append(f"- {timestamp} `approval_pending` {detail}")
                continue

            if event_type == "approval_inserted":
                approvals_inserted += 1
                timeline_lines.append(f"- {timestamp} `approval_inserted` {detail}")
                continue

            if event_type in {"approval_rejected", "error", "live_error", "audio_error"}:
                timeline_lines.append(f"- {timestamp} `{event_type}` {title}: {detail}")
                continue

            if event_type == "live_stopped":
                live_closed += 1
                timeline_lines.append(f"- {timestamp} `live_stopped` {title}: {detail}")
                continue

            if event_type in {"audio_started", "live_starting", "live_ready", "qa_native_started", "qa_native_ready"}:
                timeline_lines.append(f"- {timestamp} `{event_type}` {title}: {detail}")

        flush_assistant()

        if transcript_lines:
            findings.append("Use the app event transcript as the canonical QA transcript; it is cleaner than raw recorder audio.")
        if screenshot_calls:
            findings.append(f"Screen capture was used {screenshot_calls} time(s); verify screenshot reasoning against the saved images when the assistant claims it cannot see something.")
        if approvals_pending or approvals_inserted:
            findings.append(f"Draft approvals observed: {approvals_pending} pending, {approvals_inserted} inserted.")
        if live_closed:
            findings.append(f"Gemini Live closed/stopped {live_closed} time(s) during the recording.")
        if tool_calls:
            findings.append(f"Tool calls observed: {tool_calls}.")

        app_transcript_text = "\n".join(["# Canonical App Transcript", "", *transcript_lines, ""]) if transcript_lines else ""
        app_timeline_text = "\n".join(["# App Event Timeline", "", *timeline_lines, ""]) if timeline_lines else ""
        return app_transcript_text, app_timeline_text, findings

    def _duration_label(self, path: Path) -> str:
        if not path.exists():
            return "n/a"
        try:
            result = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=20,
            )
            seconds = float((result.stdout or "0").strip() or 0)
            return f"{seconds:.1f}s"
        except Exception:
            return "unknown"

    def _write_review(
        self,
        session_dir: Path,
        manifest: Dict[str, Any],
        *,
        frame_note: str,
        audio_note: str,
        transcript_note: str,
        transcript_text: str,
        user_transcript_note: str = "",
        user_transcript_text: str = "",
        system_transcript_note: str = "",
        system_transcript_text: str = "",
        app_transcript_text: str = "",
        app_timeline_text: str = "",
        app_findings: Optional[list[str]] = None,
    ) -> Path:
        events = self._read_events(session_dir)
        files = manifest.get("files", {}) if isinstance(manifest.get("files"), dict) else {}
        recording_path = session_dir / str(files.get("recording") or "recording.mp4")
        audio_path = session_dir / str(files.get("audio") or "audio.wav")
        user_audio_path = session_dir / str(files.get("userAudio") or "user_audio.wav")
        voice_user_audio_path = session_dir / str(files.get("voiceProcessedUserAudio") or "voice_processed_user_audio.wav")
        system_audio_path = session_dir / str(files.get("systemAudio") or "system_audio.wav")
        lines = [
            f"# QA Review: {manifest.get('appName') or 'Native Desktop QA'}",
            "",
            f"- Session: {manifest.get('id')}",
            f"- Flow: {manifest.get('flowName') or 'n/a'}",
            f"- Created: {manifest.get('createdAt')}",
            f"- Finished: {manifest.get('finishedAt') or 'n/a'}",
            "- Capture: Native desktop via ffmpeg AVFoundation",
            f"- Recording: {manifest.get('files', {}).get('recording') or 'n/a'}",
            f"- Recording duration: {self._duration_label(recording_path)}",
            f"- User audio duration: {self._duration_label(user_audio_path)}",
            f"- Voice-processed user audio duration: {self._duration_label(voice_user_audio_path)}",
            f"- System audio duration: {self._duration_label(system_audio_path)}",
            f"- Stills: {len(manifest.get('stills') or [])}",
            f"- Frames: {frame_note}",
            f"- Audio: {audio_note}",
            f"- Transcript: {transcript_note}",
            f"- User microphone transcript: {user_transcript_note or 'n/a'}",
            f"- System audio transcript: {system_transcript_note or 'n/a'}",
            "",
        ]
        if app_findings:
            lines += ["## QA Findings", ""]
            lines += [f"- {finding}" for finding in app_findings]
            lines.append("")
        if app_transcript_text:
            lines += ["## Canonical App Transcript", ""]
            lines += app_transcript_text.splitlines()[2:]
            lines.append("")
        if app_timeline_text:
            lines += ["## App Event Timeline", ""]
            lines += app_timeline_text.splitlines()[2:]
            lines.append("")
        if transcript_text:
            lines += ["## Raw Recorder Audio Transcript (Diagnostic)", "", transcript_text, ""]
        if user_transcript_text:
            lines += ["## Raw User Microphone Transcript (Diagnostic)", "", user_transcript_text, ""]
        if system_transcript_text:
            lines += ["## Raw System Audio Transcript (Diagnostic)", "", system_transcript_text, ""]
        lines += ["## Raw Event Log", ""]
        if not events:
            lines.append("- No events recorded.")
        for event in events:
            timestamp = event.get("timestamp") or ""
            event_type = event.get("type") or "qa.event"
            payload = json.dumps(event.get("payload") or {}, ensure_ascii=False)
            lines.append(f"- {timestamp} `{event_type}` {payload}")
        review_path = session_dir / "review.md"
        review_path.write_text("\n".join(lines) + "\n")
        return review_path

    def _append_event(self, session_dir: Path, event_type: str, payload: Any) -> None:
        event = {"timestamp": utc_now(), "type": event_type, "payload": safe_payload(payload)}
        with (session_dir / "events.jsonl").open("a") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")

    def _read_events(self, session_dir: Path) -> list[Dict[str, Any]]:
        path = session_dir / "events.jsonl"
        if not path.exists():
            return []
        events = []
        for line in path.read_text().splitlines():
            if not line.strip():
                continue
            try:
                events.append(json.loads(line))
            except Exception:
                pass
        return events

    def _read_manifest(self, session_dir: Path) -> Dict[str, Any]:
        return json.loads((session_dir / "manifest.json").read_text())

    def _write_manifest(self, session_dir: Path, manifest: Dict[str, Any]) -> None:
        (session_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
