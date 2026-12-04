"""Development only: save screenshots of every page and the main states.

  python desktop/main.py --screenshots <dir> --theme light|dark [--scale 1.5]
Polling is stopped and states are set by hand, so no bridge is needed.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import QObject, QTimer

from .core import (CALCULATOR_READBACK_TIMEOUT, CHECK_FIRST, COPY_INTERRUPTED, COPYING_CALCULATOR_FILES,
                   DIFFERENT_CALCULATOR, PAGE_DIFFERS, PAGE_NAME, RECHECK_PAGE, bundled_ndless_files,
                   calculator_files, setup_steps)
from .support import compatibility

FILES_READY = dict(ndlessFolder=True, ndlessFiles=[path.name for path in bundled_ndless_files(calculator_files()[1])],
                   page=True, pageSha256=None)
try:
    FILES_READY["pageSize"] = calculator_files()[0].stat().st_size
except OSError:
    FILES_READY["pageSize"] = None
EXAMPLE_OLD_PAGE_SIZE = (FILES_READY["pageSize"] or 0) + 1
EXAMPLE_OLD_PAGE_HASH = hashlib.sha256(b"example older NspireAI page").hexdigest()
CONTEXT_CUT_PACKS = [dict(name="Calculus", files=["notes.txt"], tokens=1800, cut=True),
                     dict(name="Linear algebra", files=[], tokens=0, cut=True)]
SETUP_DONE = setup_steps(ti_found=True, student_running=False, connected=True, check=FILES_READY,
                         signed_in=True, api_key_saved=False)
SETUP_INCOMPLETE = setup_steps(ti_found=True, student_running=False, connected=None, check={},
                               signed_in=False, api_key_saved=False)
SETUP_MISSING_TI = setup_steps(ti_found=False, student_running=None, connected=None, check={},
                               signed_in=None, api_key_saved=False)
SETUP_STUDENT_OPEN = setup_steps(ti_found=True, student_running=True, connected=None, check={},
                                  signed_in=False, api_key_saved=False)


def checked(model, version, **files):
    record = dict(platformName=model, os=version, **files)
    return dict(compatibility(record), **files, id="serial:example", time="2026-12-03T12:00:00-05:00")


def checked_setup(**updates):
    check = checked("CX II CAS", "6.4.0.74", **(FILES_READY | updates))
    if check.get("pendingCopies"):
        check["message"] += "\n" + COPY_INTERRUPTED
    steps = setup_steps(ti_found=True, student_running=False, connected=True, check=check,
                        signed_in=True, api_key_saved=False)
    return dict(lastCheck=check, setupSteps=steps)


STATES = {
    "stopped": dict(bridge="stopped", bridgeText="Stopped", pageState="", helperState="", pageMayBeOpen=False,
                    signedIn=True, email="student@example.com", planUsage=True, restartPending=False, busy=""),
    "waiting": dict(bridge="waiting", bridgeText="Waiting for the calculator", pageMayBeOpen=False),
    "ready": dict(bridge="running", bridgeText="Running", pageState="none", helperState="running"),
    "open": dict(bridge="running", bridgeText="Running", pageState="open", helperState="running",
                 pageMayBeOpen=True, restartPending=True),
    "signedout": dict(bridge="stopped", bridgeText="Stopped", pageState="", pageMayBeOpen=False,
                      restartPending=False, signedIn=False, email="", planUsage=False),
    "plan-disabled": dict(bridge="stopped", bridgeText="Stopped", pageState="", pageMayBeOpen=False,
                          restartPending=False, signedIn=True, email="student@example.com", planUsage=False),
    "usage-limit": dict(bridge="running", bridgeText="Running", pageState="none", pageMayBeOpen=False,
                        restartPending=False, signedIn=True, email="student@example.com", planUsage=True,
                        chatgptUsageLimitAt=1700000000.0),
    "setup-first-run": dict(setupSteps=SETUP_INCOMPLETE, signedIn=False, planUsage=False),
    "setup-missing-ti": dict(setupSteps=SETUP_MISSING_TI, tiFound=False, signedIn=False, planUsage=False),
    "setup-reopened": dict(forceSetup=True, lastCheck=checked("CX II CAS", "6.4.0.74", **FILES_READY)),
    "setup-older-page": checked_setup(pageSize=EXAMPLE_OLD_PAGE_SIZE),
    "setup-same-size-older-page": checked_setup(pageSha256=EXAMPLE_OLD_PAGE_HASH),
    "setup-page-refused": checked_setup(pageDiffers=True),
    "setup-unknown-page-size": checked_setup(pageSize=None),
    "setup-pending-page": checked_setup(pendingCopies=[PAGE_NAME]),
    "check-running": dict(setupSteps=SETUP_INCOMPLETE, busy="check-calculator",
                          calculatorProgress="Checking the calculator…"),
    "check-supported": dict(lastCheck=checked("CX II CAS", "6.4.0.74", **FILES_READY)),
    "check-untested": dict(setupSteps=SETUP_INCOMPLETE, lastCheck=checked("CX II CAS", "6.2.0.333")),
    "check-unsupported": dict(setupSteps=SETUP_INCOMPLETE, lastCheck=checked("CX II CAS", "6.5.0.1")),
    "check-unsupported-model": dict(setupSteps=SETUP_INCOMPLETE, lastCheck=checked("CX II-T", "6.4.0.74")),
    "check-unknown": dict(setupSteps=SETUP_INCOMPLETE, lastCheck=checked(None, None)),
    "check-timeout": dict(setupSteps=SETUP_INCOMPLETE),
    "check-blocked-bridge": dict(bridge="running", bridgeText="Running", calculatorConnected=True),
    "check-blocked-student": dict(setupSteps=SETUP_STUDENT_OPEN, studentRunning=True),
    "page-never-opened": dict(bridge="running", bridgeText="Running", pageState="none",
                              calculatorConnected=True, showPageHint=True),
    "install-check-first": dict(setupSteps=SETUP_INCOMPLETE),
    "install-unsupported": dict(setupSteps=SETUP_INCOMPLETE, lastCheck=checked("CX II CAS", "6.5.0.1")),
    "install-unknown": dict(setupSteps=SETUP_INCOMPLETE, lastCheck=checked(None, None)),
    "install-confirm": dict(setupSteps=SETUP_INCOMPLETE,
                            lastCheck=checked("CX II CAS", "6.4.0.74", page=False)),
    "install-replace": checked_setup(pageSize=EXAMPLE_OLD_PAGE_SIZE),
    "install-unknown-page-size": checked_setup(pageSize=None),
    "install-recheck-page": dict(setupSteps=SETUP_INCOMPLETE),
    "install-copying": dict(setupSteps=SETUP_INCOMPLETE, busy="install-calculator",
                            calculatorProgress=COPYING_CALCULATOR_FILES),
    "install-different-device": dict(setupSteps=SETUP_INCOMPLETE,
                                     lastCheck=checked("CX II CAS", "6.4.0.74", page=False)),
    "check-multiple-devices": dict(setupSteps=SETUP_INCOMPLETE),
    "check-usb-busy": dict(setupSteps=SETUP_INCOMPLETE),
    "install-success": dict(lastCheck=checked("CX II CAS", "6.4.0.74", **FILES_READY)),
    "install-failed": dict(setupSteps=SETUP_INCOMPLETE),
    "install-readback-timeout": checked_setup(pendingCopies=[PAGE_NAME]),
    "api-ready": dict(useApiKey=True, apiKeySaved=True, signedIn=False, planUsage=False),
    "api-no-key": dict(useApiKey=True, setupSteps=SETUP_INCOMPLETE, signedIn=False, planUsage=False),
    "api-restart": dict(bridge="running", bridgeText="Running", useApiKey=True, apiKeySaved=True,
                        backend="chatgpt", restartPending=True),
    "api-restart-needs-key": dict(bridge="running", bridgeText="Running", useApiKey=True,
                                  setupSteps=SETUP_INCOMPLETE, backend="chatgpt", restartPending=True),
}

NOTICES = {
    "notice": ("warning", "Close TI-Nspire Student Software first.", ""),
    "home-check-blocked-bridge": ("warning", "Stop the bridge first", ""),
    "home-check-blocked-student": ("warning", "Close TI-Nspire Student Software first", ""),
    "home-check-timeout": ("warning", "The calculator did not answer in time. Check the USB cable and try again.", ""),
    "home-install-check-first": ("warning", CHECK_FIRST, ""),
    "home-install-recheck-page": ("warning", RECHECK_PAGE, ""),
    "home-install-page-differs": ("warning", PAGE_DIFFERS, ""),
    "home-install-different-device": ("warning", DIFFERENT_CALCULATOR, ""),
    "home-check-multiple-devices": ("warning", "More than one calculator is connected; unplug the others", ""),
    "home-check-usb-busy": ("warning", "Stop the bridge first", ""),
    "home-install-success": ("success", "Calculator files are ready.", ""),
    "home-install-failed": ("warning", "Could not copy all the files. Check the USB cable and try again.", ""),
    "home-install-readback-timeout": ("warning", CALCULATOR_READBACK_TIMEOUT, ""),
    "settings-advanced-invalid": ("warning", "Enter a valid OpenAI API key.", ""),
    "settings-advanced-saved": ("success", "OpenAI API key saved.", ""),
    "settings-advanced-removed": ("success", "OpenAI API key removed.", ""),
}

def capture(app, window, controller, folder: Path, scheme: str):
    folder.mkdir(parents=True, exist_ok=True)
    controller.timer.stop()
    controller.chat_timer.stop()
    steps = []
    for name, state in STATES.items():
        steps.append((f"home-{name}", 0, state))
    steps.append(("home-setup-narrow", 0, STATES["setup-first-run"]))
    steps.append(("context", 1, STATES["stopped"]))
    steps.append(("context-cache-limit", 1, STATES["stopped"]))
    steps.append(("settings", 2, STATES["stopped"]))
    steps.append(("settings-signedout", 2, STATES["signedout"]))
    steps.append(("settings-expired-account", 2, dict(STATES["signedout"], canForgetAccount=True)))
    steps.append(("settings-running", 2, dict(STATES["ready"], restartPending=True)))
    steps.append(("settings-full", 2, STATES["stopped"]))  # tall window: the whole page
    steps.append(("settings-advanced-off", 2, STATES["stopped"]))
    steps.append(("settings-advanced-empty", 2, STATES["api-no-key"]))
    steps.append(("settings-advanced-input", 2, STATES["api-no-key"]))
    steps.append(("settings-advanced-invalid", 2, STATES["api-no-key"]))
    steps.append(("settings-advanced-saved", 2, STATES["api-ready"]))
    steps.append(("settings-advanced-removed", 2, STATES["api-no-key"]))
    steps.append(("log", 3, STATES["stopped"]))
    steps.append(("notice", 0, STATES["stopped"]))
    steps.append(("plan-welcome", 0, dict(STATES["stopped"], planNoticePending=True)))

    normal_width, normal_height = window.width(), window.height()
    defaults = dict(controller.state, **STATES["stopped"])
    defaults.update(setupSteps=SETUP_DONE, tiFound=True, studentRunning=False, lastCheck={})
    settings = window.findChild(QObject, "settingsPage")
    key_input = window.findChild(QObject, "apiKeyInput")
    install_notice = window.findChild(QObject, "installNotice")
    install_notice.setProperty("enter", None)
    install_notice.setProperty("exit", None)

    def run(index=0):
        if index > 0:
            image = window.grabWindow()
            path = folder / f"{scheme}-{steps[index - 1][0]}.png"
            if not image.save(str(path)):
                raise RuntimeError(f"Could not save {path}")
        if index == len(steps):
            app.quit()
            return
        name, page, state = steps[index]
        window.clearNotices()
        install_notice.close()
        window.setWidth(window.minimumWidth() if name == "home-setup-narrow" else normal_width)
        window.setHeight(1250 if name == "settings-full" else normal_height)
        key_input.setProperty("text", "example" if name == "settings-advanced-input" else "")
        controller._set(**(defaults | state))
        if page == 1:
            controller._context_packs = CONTEXT_CUT_PACKS if name == "context-cache-limit" else []
            controller.contextPacksChanged.emit()
        window.setProperty("currentPage", page)
        if page == 2:
            QTimer.singleShot(100, lambda: settings.scrollToAdvanced(name.startswith("settings-advanced")))
        if name in ("home-install-confirm", "home-install-replace", "home-install-unknown-page-size",
                    "home-install-unsupported", "home-install-unknown"):
            with_check = controller.state["lastCheck"]
            # Screenshot mode uses a temporary profile and never contacts the calculator.
            controller.core.set_app_setting("last_calculator_check", with_check)
            controller.requestInstall()
        if name in NOTICES:
            controller.notice.emit(*NOTICES[name])
        QTimer.singleShot(700, lambda: run(index + 1))
    run()


def capture_live(app, window, folder: Path, scheme: str):
    """Every page as it really is (status polled from the running bridge)."""
    folder.mkdir(parents=True, exist_ok=True)
    pages = ["home", "context", "settings", "log"]

    def run(index=0):
        if index > 0:
            window.grabWindow().save(str(folder / f"live-{scheme}-{pages[index - 1]}.png"))
        if index == len(pages):
            app.quit()
            return
        window.setProperty("currentPage", index)
        QTimer.singleShot(2500, lambda: run(index + 1))
    run()
