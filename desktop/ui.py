"""The window, tray icon and single-instance handling (PySide6 + QML)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import traceback

from PySide6.QtCore import (QObject, Property, QTimer, QUrl, Qt, Signal, Slot)
from PySide6.QtGui import QAction, QColor, QDesktopServices, QFontDatabase, QGuiApplication, QIcon, QPalette
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .core import (AppCore, COPYING_CALCULATOR_FILES, CREATE_NO_WINDOW, DEFAULT_OPENAI_MODEL, ROOT, SETUP_HELP_URL,
                   STOP_BRIDGE_FIRST, UserError, bridge_restart_pending,
                   is_problem, license_file, require_install_check, script_command, setup_steps)
from bridge.winhost import CLOSE_STUDENT

HERE = Path(__file__).resolve().parent
ICON = ROOT / "packaging" / "app" / "icon" / "NspireAI.ico"
INSTANCE_NAME = "NspireAI-app-" + os.environ.get("USERNAME", "user")

BRIDGE_TEXT = {
    "stopped": "Stopped",
    "starting": "Starting…",
    "waiting": "Waiting for the calculator",
    "running": "Running",
}


def version_info() -> dict:
    """VERSION (+ build-info.json written by the build, if any)."""
    info = {"version": "dev", "git_sha": "", "build_date": "", "page_sha256": ""}
    try:
        info["version"] = (ROOT / "VERSION").read_text(encoding="ascii").strip()
    except OSError:
        pass
    try:
        info.update(json.loads((ROOT / "build-info.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return info


def ti_status() -> tuple[bool, str]:
    from bridge.winhost import locate_ti_home
    try:
        locate_ti_home()
        return True, ""
    except (OSError, RuntimeError) as exc:
        return False, str(exc)


class Controller(QObject):
    """Everything QML sees. Slow calls run on worker threads; results come back as signals."""

    stateChanged = Signal()
    logChanged = Signal()
    contextPacksChanged = Signal()
    modelsChanged = Signal()
    notice = Signal(str, str, str)        # severity (info|success|warning|error), title, message
    showWindow = Signal()
    windowHidden = Signal()               # the window was closed (QML onClosing)
    quitRequested = Signal()
    confirmInstall = Signal(bool)
    _result = Signal(object)

    def __init__(self, core: AppCore):
        super().__init__()
        self.core = core
        self._state = {"bridge": "stopped", "bridgeText": "Stopped", "pageState": "", "helperState": "",
                       "helperRestarts": 0, "chatgptUsageLimitAt": None, "planNoticePending": False,
                       "pageMayBeOpen": False, "busy": "", "signedIn": False,
                       "email": "", "planUsage": False, "canForgetAccount": False,
                       "chatError": "", "signingIn": False,
                       "model": "", "reasoning": "high", "keepAwake": "display", "web": True,
                       "extraPrompt": "", "autoStart": False, "restartPending": False, "tiFound": True, "tiError": "",
                       "backend": "", "calculatorConnected": None, "showPageHint": False, "lastCheck": {},
                       "calculatorProgress": "", "studentRunning": None, "chatChecked": False,
                       "setupSteps": [], "forceSetup": False, "useApiKey": False, "apiKeySaved": False,
                       "apiModel": DEFAULT_OPENAI_MODEL, "defaultApiModel": DEFAULT_OPENAI_MODEL}
        self._log: list[str] = []
        self._log_size = -1
        self._context_packs: list = []
        self._models: list = []
        self._models_account = None
        self._model_request = None
        self._chat_status_request = None
        self._applied_env = None
        self._version = version_info()
        self._polling = False
        self._launching_env = None
        self._result.connect(lambda fn: fn())
        self.timer = QTimer(self, interval=1500, timeout=self.poll)
        self.chat_timer = QTimer(self, interval=15000, timeout=self.refresh_chat)
        self._read_settings()

    # ----- plumbing ------------------------------------------------------

    def _run(self, work, done=None, *, failed=None, busy: str = "", quiet: bool = False):
        """Run work() on a thread; done(result), or an error notice and failed(), on the GUI thread."""
        if busy:
            self._set(busy=busy)

        def target():
            try:
                result = work()
                error = None
            except UserError as exc:
                result, error = None, ("warning", str(exc))
            except Exception as exc:  # shown, and written to the log for diagnostics
                traceback.print_exc()
                result, error = None, ("error", f"{type(exc).__name__}: {exc}")

            def finish():
                if busy:
                    self._set(busy="")
                if error and quiet:
                    print("background task failed: " + error[1], file=sys.stderr)
                    if failed:
                        failed()
                elif error:
                    severity, text = error
                    title, _, rest = text.partition("\n")
                    self.notice.emit(severity, title, rest)
                    if failed:
                        failed()
                elif done:
                    done(result)
                self.poll()
            self._result.emit(finish)
        threading.Thread(target=target, daemon=True).start()

    def _set(self, *, force=False, **changes):
        if force or any(self._state.get(k) != v for k, v in changes.items()):
            self._state.update(changes)
            self.stateChanged.emit()

    @Property("QVariantMap", notify=stateChanged)
    def state(self):
        return self._state

    @Property("QVariantList", notify=logChanged)
    def log(self):
        return self._log

    @Property("QVariantList", notify=contextPacksChanged)
    def contextPacks(self):
        return self._context_packs

    @Property("QVariantList", notify=modelsChanged)
    def models(self):
        return self._models

    @Property("QVariantMap", constant=True)
    def version(self):
        return self._version

    @Property(str, constant=True)
    def logPath(self):
        return str(self.core.log_path)

    @Property(str, constant=True)
    def dataPath(self):
        return str(self.core.home)

    # ----- status --------------------------------------------------------------

    @Slot()
    def poll(self):
        if self._polling:
            return
        self._polling = True
        ti_found = self._state["tiFound"]

        def work():
            status = self.core.status()
            try:
                student_running = self.core.student_running()
            except OSError:
                student_running = None
            return status, student_running, None if ti_found else ti_status()

        def done(status, student_running, ti):
            self._set(bridge=status.bridge, bridgeText=BRIDGE_TEXT[status.bridge], pageState=status.page_state,
                      helperState=status.helper_state, helperRestarts=status.helper_restarts,
                      chatgptUsageLimitAt=status.chatgpt_usage_limit_at if status.bridge == "running" else None,
                      pageMayBeOpen=status.page_may_be_open, web=self.core.web_enabled(),
                      backend=status.backend, calculatorConnected=status.calculator_connected,
                      showPageHint=status.show_page_hint, studentRunning=student_running)
            if ti is not None:
                self._set(tiFound=ti[0], tiError=ti[1])
            if status.bridge == "running" and self._applied_env is None:
                self._applied_env = self._launching_env or self._env_snapshot()
            if status.bridge == "stopped":
                self._applied_env = None
                self._launching_env = None
            self._update_restart_pending()
            self._update_setup()

        def target():
            try:
                result = work()
                self._result.emit(lambda: done(*result))
            finally:
                self._polling = False
        threading.Thread(target=target, daemon=True).start()

    @Slot()
    def refresh_chat(self):
        if self._state["useApiKey"]:
            return
        request = self._chat_status_request = object()

        def done(chat):
            if request is not self._chat_status_request:
                return
            using_api = self._state["useApiKey"]
            account = chat.account if chat.signed_in and chat.plan_usage else None
            account_changed = account != self._models_account
            if account_changed:
                self._models_account = account
                self._model_request = None
                self._models = []
            self._set(signedIn=chat.signed_in, email=chat.email, planUsage=chat.plan_usage,
                      canForgetAccount=chat.can_forget_account,
                      chatError=chat.error, chatChecked=not chat.error,
                      planNoticePending=bool(not using_api and chat.signed_in and chat.plan_usage
                      and not self.core.app_settings().get("plan_notice_shown", False)))
            if account_changed:
                self.modelsChanged.emit()
            self._update_setup()
            if not using_api and chat.signed_in and chat.plan_usage and not self._models:
                self.loadModels()
        self._run(self.core.chat_status, done)

    def _read_settings(self, *, force=False):
        env = self.core.env_values()
        settings = self.core.app_settings()
        ti = ti_status()
        use_api_key = settings.get("use_api_key", False)
        self._set(force=force, model=env.get("CHATGPT_MODEL", ""),
                  reasoning=env.get("CHATGPT_REASONING", "high").lower(),
                  keepAwake=env.get("NSPIREAI_KEEP_AWAKE", "display").lower(), web=self.core.web_enabled(),
                  extraPrompt=env.get("NSPIREAI_EXTRA_PROMPT", ""),
                  autoStart=settings.get("start_bridge_on_open") is True,
                  tiFound=ti[0], tiError=ti[1], lastCheck=self.core.last_calculator_check(),
                  useApiKey=use_api_key, apiKeySaved=self.core.api_key_stamp() is not None,
                  apiModel=self.core.api_model(settings),
                  planNoticePending=False if use_api_key else self._state["planNoticePending"])
        self._update_setup()

    def _update_setup(self):
        s = self._state
        signed_in = s["signedIn"] and s["planUsage"] if s["chatChecked"] else None
        self._set(setupSteps=setup_steps(ti_found=s["tiFound"], student_running=s["studentRunning"],
                                        connected=s["calculatorConnected"], check=s["lastCheck"],
                                        signed_in=False if s["useApiKey"] else signed_in,
                                        api_key_saved=s["apiKeySaved"]))

    def _env_snapshot(self):
        env = self.core.env_values()
        common = tuple(env.get(key, "") for key in ("NSPIREAI_KEEP_AWAKE", "NSPIREAI_EXTRA_PROMPT"))
        if self._state["useApiKey"]:
            return ("openai", self._state["apiModel"], self.core.api_key_stamp(), *common)
        return ("chatgpt", env.get("CHATGPT_MODEL", ""), env.get("CHATGPT_REASONING", ""), *common)

    def _update_restart_pending(self):
        desired = self._env_snapshot()
        self._set(restartPending=bridge_restart_pending(
            self._state["bridge"], self._state["backend"], desired[0], self._applied_env, desired))

    # ----- actions -------------------------------------------------------------

    @Slot()
    def start(self):
        if self._state["busy"]:
            return
        self._launching_env = self._env_snapshot()

        def progress(stage):
            self._result.emit(lambda: self._set(bridge=stage, bridgeText=BRIDGE_TEXT[stage]))

        def done(result):
            if result.outcome == "running":
                self._applied_env = self._launching_env
            if result.outcome == "starting":
                self.notice.emit("info", "The bridge is still starting", "Check the log if this takes long.")
        self._set(bridge="starting", bridgeText=BRIDGE_TEXT["starting"])
        self._run(lambda: self.core.start(progress), done, busy="start")

    @Slot()
    def stop(self):
        self._run(self.core.stop, lambda message: self._set(restartPending=False), busy="stop")

    @Slot()
    def restart(self):
        def done(_message):
            self.start()
        self._run(self.core.stop, done, busy="stop")

    @Slot()
    def windowClosed(self):
        # QML calls this: PySide cannot convert QQuickCloseEvent for a Python slot.
        self.windowHidden.emit()

    @Slot()
    def requestQuit(self):
        """Quit = Stop's rules first (refused while the calculator page may be open).
        Always the real Stop flow, never the last polled state: it answers "not
        running" at once when there is no bridge."""
        if self._state["busy"] in ("check-calculator", "install-calculator"):
            self.showWindow.emit()
            return
        self._run(self.core.stop, lambda _message: self.quitRequested.emit(),
                  failed=self.showWindow.emit, busy="quit")

    # ----- calculator setup ----------------------------------------------------

    def _calculator_task(self, work, *, busy, message, success):
        if self._state["busy"]:
            return
        self._set(calculatorProgress=message)

        def finish(result=None):
            self._set(lastCheck=self.core.last_calculator_check(), calculatorProgress="")
            self._update_setup()
            if result is not None and success:
                self.notice.emit("success", success, "")

        self._run(work, finish, failed=finish, busy=busy)

    @Slot()
    def checkCalculator(self):
        self._calculator_task(self.core.check_calculator, busy="check-calculator",
                              message="Checking the calculator…", success="")

    @Slot()
    def requestInstall(self):
        if self._state["busy"]:
            return
        if self._state["bridge"] != "stopped":
            self.notice.emit("warning", STOP_BRIDGE_FIRST, "")
        elif self._state["studentRunning"]:
            self.notice.emit("warning", CLOSE_STUDENT, "")
        else:
            check = self.core.last_calculator_check()
            try:
                require_install_check(check)
                replace_page = self.core.confirm_page_replacement(check)
            except UserError as exc:
                self.notice.emit("warning", str(exc), "")
                return
            self.confirmInstall.emit(replace_page)

    @Slot(bool)
    def installCalculator(self, replace_page=False):
        def progress(message):
            self._result.emit(lambda: self._set(calculatorProgress=message))

        self._calculator_task(lambda: self.core.install_calculator(progress, replace_page=replace_page),
                              busy="install-calculator", message=COPYING_CALCULATOR_FILES,
                              success="Calculator files are ready.")

    @Slot()
    def showSetupChecklist(self):
        self._read_settings()
        self._set(forceSetup=True)

    @Slot()
    def hideSetupChecklist(self):
        self._set(forceSetup=False)

    @Slot(str)
    def openSetupHelp(self, anchor):
        QDesktopServices.openUrl(QUrl(SETUP_HELP_URL + anchor))

    @Slot()
    def signIn(self):
        """The same flow as "chatgpt.py signin": the browser opens; the token file is written by it."""
        self._set(signingIn=True)

        def work():
            result = subprocess.run(script_command("scripts/chatgpt.py", "signin"), capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=240,
                                    creationflags=CREATE_NO_WINDOW,
                                    env=dict(os.environ, NSPIREAI_HOME=str(self.core.home)))
            if result.returncode != 0:
                raise UserError("Sign-in did not finish.\n" + (result.stderr.strip().splitlines() or [""])[-1])
            return result.stdout.strip().splitlines()[-1] if result.stdout.strip() else "Signed in."

        def done(message):
            self._set(signingIn=False)
            self.notice.emit("success", message, "")
            self.refresh_chat()
        self._run(work, done, failed=lambda: self._set(signingIn=False))

    @Slot()
    def signOut(self):
        def work():
            result = subprocess.run(script_command("scripts/chatgpt.py", "signout"), capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=240,
                                    creationflags=CREATE_NO_WINDOW,
                                    env=dict(os.environ, NSPIREAI_HOME=str(self.core.home)))
            return (result.stdout.strip() or result.stderr.strip() or "Signed out.").splitlines()[-1]
        self._run(work, lambda message: (self.notice.emit("info", message, ""), self.refresh_chat()))

    # ----- settings --------------------------------------------------------------

    @Slot()
    def acknowledgePlanNotice(self):
        self.core.set_app_setting("plan_notice_shown", True)
        self._set(planNoticePending=False)

    @Slot()
    def loadModels(self):
        if (self._state["useApiKey"] or not self._state["signedIn"] or not self._state["planUsage"]
                or self._model_request is not None):
            return
        request = self._model_request = object()

        def done(models):
            if request is not self._model_request:
                return
            self._model_request = None
            self._models = [{"name": name, "slug": slug} for name, slug in models]
            self.modelsChanged.emit()

        def failed():
            if request is self._model_request:
                self._model_request = None
        self._run(self.core.models, done, failed=failed, quiet=True)

    @Slot(str, str)
    def setEnv(self, key, value):
        if (self.core.env_values().get(key) or "") == (value or ""):
            return
        try:
            self.core.set_env_value(key, value or None)
        except UserError as exc:
            self.notice.emit("warning", str(exc), "")
        self._read_settings()
        self._update_restart_pending()

    @Slot(bool)
    def setWeb(self, enabled):
        try:
            self.core.set_web(enabled)
        except UserError as exc:
            self.notice.emit("warning", str(exc), "")
        # Reevaluate the switch binding even if the saved value did not change.
        self._read_settings(force=True)

    @Slot(bool)
    def setAutoStart(self, enabled):
        self.core.set_app_setting("start_bridge_on_open", bool(enabled))
        self._read_settings()

    @Slot(bool)
    def setApiMode(self, enabled):
        if self._state["busy"]:
            self._read_settings(force=True)
            return
        self.core.set_app_setting("use_api_key", enabled)
        self._read_settings()
        self._update_restart_pending()
        if not enabled:
            self.refresh_chat()

    @Slot(str)
    def saveApiKey(self, key):
        self._change_api_key(lambda: self.core.save_api_key(key), "OpenAI API key saved.")

    @Slot()
    def removeApiKey(self):
        self._change_api_key(self.core.remove_api_key, "OpenAI API key removed.")

    def _change_api_key(self, work, message):
        if self._state["busy"]:
            return

        def done(_):
            self._read_settings()
            self._update_restart_pending()
            self.notice.emit("success", message, "")

        self._run(work, done, busy="api-key")

    @Slot(str)
    def setApiModel(self, model):
        try:
            self.core.set_api_model(model)
        except UserError as exc:
            self.notice.emit("warning", str(exc), "")
        self._read_settings(force=True)
        self._update_restart_pending()

    # ----- context packs -----------------------------------------------------------------

    @Slot()
    def refreshContextPacks(self):
        def done(packs):
            self._context_packs = packs
            self.contextPacksChanged.emit()
        self._run(self.core.context_packs, done, busy="context" if not self._context_packs else "")

    @Slot(str, "QVariantList", result=str)
    def addContextPack(self, name, urls):
        try:
            self.core.add_context_pack(name, [QUrl(u).toLocalFile() if "://" in str(u) else str(u) for u in urls])
        except UserError as exc:
            return str(exc)
        self.refreshContextPacks()
        return ""

    @Slot(str, result=str)
    def checkPackName(self, name):
        try:
            name = self.core.check_pack_name(name)
        except UserError as exc:
            return str(exc)
        if (self.core.context_dir / name).exists():
            return f"A context pack named {name} already exists."
        return ""

    @Slot(str, "QVariantList")
    def addFiles(self, name, urls):
        def work():
            return self.core.add_files(name, [QUrl(u).toLocalFile() if "://" in str(u) else str(u) for u in urls])
        self._run(work, lambda count: self.refreshContextPacks())

    @Slot(str)
    def removeContextPack(self, name):
        self._run(lambda: self.core.remove_context_pack(name),
                  lambda _: self.notice.emit("info", f"{name} moved to the Recycle Bin", ""))

    # ----- log ------------------------------------------------------------------------

    @Slot()
    def refreshLog(self):
        try:
            size = self.core.log_path.stat().st_size
        except OSError:
            size = 0
        if size == self._log_size:
            return
        self._log_size = size
        self._log = [{"text": line, "problem": is_problem(line)} for line in self.core.log_lines(500)]
        self.logChanged.emit()

    @Slot()
    def copyDiagnostics(self):
        def done(text):
            QGuiApplication.clipboard().setText(text)
            self.notice.emit("success", "Diagnostics copied.", "Read it before posting it publicly.")
        self._run(lambda: self.core.diagnostics(self._version), done)

    # ----- shell ------------------------------------------------------------------------

    @Slot()
    def openLicenses(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(license_file())))

    @Slot()
    def openSource(self):
        QDesktopServices.openUrl(QUrl("https://github.com/InxlingGamer/NspireAI"))

    @Slot()
    def openLog(self):
        if not self.core.log_path.exists():
            self.notice.emit("info", "There is no log yet", "It starts when the bridge starts.")
            return
        subprocess.Popen(["notepad.exe", str(self.core.log_path)], creationflags=CREATE_NO_WINDOW)

    @Slot(str)
    def openFolder(self, path):
        path = path or str(self.core.home)
        Path(path).mkdir(parents=True, exist_ok=True)
        os.startfile(path)  # noqa: S606 (Explorer at a folder the app owns)

    @Slot()
    def openContextFolder(self):
        self.openFolder(str(self.core.context_dir))


def apply_palette(app: QApplication, dark: bool):
    """One accent (the icon's teal). FluentWinUI3 reads palette.accent."""
    palette = app.palette()
    accent = QColor("#4CC2C4") if dark else QColor("#0E6E73")
    palette.setColor(QPalette.ColorRole.Accent, accent)
    palette.setColor(QPalette.ColorRole.Highlight, accent)
    palette.setColor(QPalette.ColorRole.Link, accent)
    app.setPalette(palette)


def _qt_messages(mode, context, message):
    if sys.stderr is not None:
        location = f" ({context.file}:{context.line})" if context.file else ""
        print(f"qt: {message}{location}", file=sys.stderr, flush=True)


def run(argv: list[str]) -> int:
    from PySide6.QtCore import qInstallMessageHandler
    qInstallMessageHandler(_qt_messages)
    QQuickStyle.setStyle("FluentWinUI3")
    os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "FluentWinUI3")
    app = QApplication([sys.argv[0], *argv])
    app.setApplicationName("NspireAI")
    app.setApplicationDisplayName("NspireAI")
    app.setOrganizationName("NspireAI")
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(QIcon(str(ICON)))

    shots = live = None
    if "--screenshots" in argv:  # development: render every page in both themes
        shots = Path(argv[argv.index("--screenshots") + 1])
    if "--live-shot" in argv:  # development: real polling, grab each page after a few seconds, quit
        shots = live = Path(argv[argv.index("--live-shot") + 1])
    scheme = None
    if "--theme" in argv:
        scheme = argv[argv.index("--theme") + 1]
        app.styleHints().setColorScheme(Qt.ColorScheme.Dark if scheme == "dark" else Qt.ColorScheme.Light)

    if shots is None:
        # Single instance: a second start brings the first window forward.
        probe = QLocalSocket()
        probe.connectToServer(INSTANCE_NAME)
        if probe.waitForConnected(300):
            probe.write(b"show\n")
            probe.waitForBytesWritten(300)
            return 0
        QLocalServer.removeServer(INSTANCE_NAME)
    server = QLocalServer()
    if shots is None:
        server.listen(INSTANCE_NAME)

    core = AppCore(home=shots / "profile") if shots is not None and live is None else AppCore()
    controller = Controller(core)
    dark = app.styleHints().colorScheme() == Qt.ColorScheme.Dark
    apply_palette(app, dark)
    app.styleHints().colorSchemeChanged.connect(lambda s: apply_palette(app, s == Qt.ColorScheme.Dark))

    families = set(QFontDatabase.families())
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("app", controller)
    engine.rootContext().setContextProperty("iconFont", "Segoe Fluent Icons" if "Segoe Fluent Icons" in families
                                            else "Segoe MDL2 Assets")
    engine.rootContext().setContextProperty("uiFont", "Segoe UI Variable Text" if "Segoe UI Variable Text" in families
                                            else "Segoe UI")
    engine.rootContext().setContextProperty("monoFont", "Cascadia Mono" if "Cascadia Mono" in families else "Consolas")
    engine.rootContext().setContextProperty("appIcon", QUrl.fromLocalFile(str(ROOT / "packaging/app/icon/icon-1024.png")))
    engine.rootContext().setContextProperty("screenshotMode", shots is not None)
    engine.load(QUrl.fromLocalFile(str(HERE / "qml" / "Main.qml")))
    if not engine.rootObjects():
        return 1
    window = engine.rootObjects()[0]

    tray = QSystemTrayIcon(QIcon(str(ICON)))
    menu = QMenu()
    open_action = QAction("Open NspireAI", menu)
    toggle_action = QAction("Start bridge", menu)
    log_action = QAction("Open log", menu)
    quit_action = QAction("Quit", menu)
    for action in (open_action, toggle_action, log_action):
        menu.addAction(action)
    menu.addSeparator()
    menu.addAction(quit_action)
    tray.setContextMenu(menu)

    def show():
        window.show()
        window.raise_()
        window.requestActivate()
        controller.timer.setInterval(1500)
        controller.poll()

    def update_tray():
        state = controller.state
        running = state["bridge"] != "stopped"
        toggle_action.setText("Stop bridge" if running else "Start bridge")
        toggle_action.setEnabled(not state["busy"])
        tray.setToolTip(f"NspireAI {controller.version['version']}: bridge {state['bridgeText'].lower()}")

    def toggle():
        (controller.stop if controller.state["bridge"] != "stopped" else controller.start)()

    open_action.triggered.connect(show)
    toggle_action.triggered.connect(toggle)
    log_action.triggered.connect(controller.openLog)
    quit_action.triggered.connect(controller.requestQuit)
    tray.activated.connect(lambda reason: show() if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                                                               QSystemTrayIcon.ActivationReason.DoubleClick) else None)
    controller.stateChanged.connect(update_tray)
    controller.showWindow.connect(show)
    controller.quitRequested.connect(lambda: (tray.hide(), app.quit()))
    update_tray()

    def on_connection():
        socket = server.nextPendingConnection()
        socket.readyRead.connect(lambda: (socket.readAll(), show()))
    server.newConnection.connect(on_connection)

    def window_closed():
        """D2: closing the window keeps a running bridge in the tray; otherwise it quits.
        Decided from a fresh status, not the last poll."""
        if shots is not None and live is None:
            app.quit()
            return
        if controller.state["busy"] in ("check-calculator", "install-calculator"):
            show()
            return

        def decide(status):
            if status.bridge == "stopped":
                tray.hide()
                app.quit()
            else:
                stay_in_tray()
        controller._run(core.status, decide, failed=stay_in_tray)

    def stay_in_tray():
        controller.timer.setInterval(5000)
        settings = core.app_settings()
        if settings.get("tray_hint_shown") is not True:
            tray.showMessage("NspireAI is still running",
                             "The bridge keeps running in the background. Use the tray icon to open NspireAI or quit.",
                             QIcon(str(ICON)), 6000)
            core.set_app_setting("tray_hint_shown", True)
    controller.windowHidden.connect(window_closed)

    if shots is None:
        tray.show()
    if shots is None or live is not None:
        controller.timer.start()
        controller.chat_timer.start()
        controller.poll()
        controller.refresh_chat()
    # NSPIREAI_APP_NO_SHORTCUTS=1: test builds leave the user's shortcuts alone.
    if shots is None and getattr(sys, "frozen", False) and os.environ.get("NSPIREAI_APP_NO_SHORTCUTS") != "1":
        def shortcuts():
            try:
                core.update_shortcuts(Path(sys.executable))
            except Exception as exc:  # never block the window over a shortcut
                print(f"shortcuts not updated: {exc}", file=sys.stderr)
        threading.Thread(target=shortcuts, daemon=True).start()
    if shots is None and core.app_settings().get("start_bridge_on_open") is True:
        QTimer.singleShot(500, lambda: controller.start() if controller.state["bridge"] == "stopped" else None)

    if live is not None:
        from .shots import capture_live
        controller.refreshContextPacks()
        QTimer.singleShot(4000, lambda: capture_live(app, window, live, scheme or "light"))
    elif shots is not None:
        from .shots import capture
        QTimer.singleShot(1500, lambda: capture(app, window, controller, shots, scheme or "light"))
    return app.exec()
