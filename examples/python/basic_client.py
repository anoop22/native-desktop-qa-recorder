from __future__ import annotations

import time

import requests


ENDPOINT = "http://127.0.0.1:5485"


def main() -> None:
    start = requests.post(
        f"{ENDPOINT}/sessions/start",
        json={
            "appName": "Example App",
            "flowName": "smoke-test",
            "tester": "local-dev",
        },
        timeout=15,
    )
    start.raise_for_status()
    session = start.json()["session"]
    print(f"Started {session['id']}")

    requests.post(
        f"{ENDPOINT}/sessions/events",
        json={
            "type": "app.qa.event",
            "title": "Example input",
            "detail": "User asked the assistant to test the recorder.",
            "payload": {"kind": "demo"},
        },
        timeout=10,
    ).raise_for_status()

    time.sleep(3)
    stop = requests.post(f"{ENDPOINT}/sessions/stop", timeout=20)
    stop.raise_for_status()
    print(stop.json()["review"]["reviewPath"])


if __name__ == "__main__":
    main()
