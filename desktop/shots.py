"""Development only: save screenshots of every page and the main states.

  python desktop/main.py --screenshots <dir> --theme light|dark [--scale 1.5]
Polling is stopped and states are set by hand, so no bridge is needed.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer

STATES = {
    "stopped": dict(bridge="stopped", bridgeText="Stopped", pageState="", helperState="", pageMayBeOpen=False,
                    signedIn=True, email="student@example.com", planUsage=True, restartPending=False, busy=""),
    "waiting": dict(bridge="waiting", bridgeText="Waiting for the calculator", pageMayBeOpen=False),
    "ready": dict(bridge="running", bridgeText="Running", pageState="none", helperState="running"),
    "open": dict(bridge="running", bridgeText="Running", pageState="open", helperState="running",
                 pageMayBeOpen=True, restartPending=True),
    "signedout": dict(bridge="stopped", bridgeText="Stopped", pageState="", pageMayBeOpen=False,
                      restartPending=False, signedIn=False, email="", planUsage=False),
}


def capture(app, window, controller, folder: Path, scheme: str):
    folder.mkdir(parents=True, exist_ok=True)
    controller.timer.stop()
    controller.chat_timer.stop()
    steps = []
    for name, state in STATES.items():
        steps.append((f"home-{name}", 0, state))
    steps.append(("courses", 1, STATES["stopped"]))
    steps.append(("settings", 2, STATES["stopped"]))
    steps.append(("settings-running", 2, dict(STATES["ready"], restartPending=True)))
    steps.append(("log", 3, STATES["stopped"]))
    steps.append(("notice", 0, STATES["stopped"]))

    def run(index=0):
        if index > 0:
            image = window.grabWindow()
            image.save(str(folder / f"{scheme}-{steps[index - 1][0]}.png"))
        if index == len(steps):
            app.quit()
            return
        name, page, state = steps[index]
        controller._set(**state)
        window.setProperty("currentPage", page)
        if name == "notice":
            controller.notice.emit("warning", "Close TI-Nspire Student Software first.", "")
        QTimer.singleShot(900, lambda: run(index + 1))
    run()


def capture_live(app, window, folder: Path, scheme: str):
    """Every page as it really is (status polled from the running bridge)."""
    folder.mkdir(parents=True, exist_ok=True)
    pages = ["home", "courses", "settings", "log"]

    def run(index=0):
        if index > 0:
            window.grabWindow().save(str(folder / f"live-{scheme}-{pages[index - 1]}.png"))
        if index == len(pages):
            app.quit()
            return
        window.setProperty("currentPage", index)
        QTimer.singleShot(2500, lambda: run(index + 1))
    run()
