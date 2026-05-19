from __future__ import annotations

import argparse
from pathlib import Path

from native_desktop_qa import NativeDesktopQARecorder


def main() -> None:
    parser = argparse.ArgumentParser(description="Rebuild analysis artifacts for a native desktop QA session.")
    parser.add_argument("session_dir", help="Path to a qa_<timestamp> session directory.")
    args = parser.parse_args()

    session_dir = Path(args.session_dir).expanduser().resolve()
    recorder = NativeDesktopQARecorder(recordings_root=session_dir.parent)
    review = recorder.rebuild_review(session_dir)
    print(review["reviewPath"])


if __name__ == "__main__":
    main()
