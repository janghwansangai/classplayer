"""ClassPlayer 프로세스끼리 이야기하는 통로 (플레이어 ↔ 통영상 탐색기).

플레이어와 탐색기는 같은 실행 파일이지만 따로 도는 프로세스다. QLocalServer 이름(사용자마다 따로)으로 찾아
JSON 한 줄을 보낸다. 무거운 모듈(mpv, yt-dlp)을 불러오지 않아 탐색기도 쓸 수 있다.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys

from PySide6.QtCore import QObject, QTimer


def _user_tag() -> str:
    import getpass
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001
        user = "user"
    return re.sub(r"[^A-Za-z0-9_.-]", "_", user)[:40]


def instance_name() -> str:
    """이미 켜진 ClassPlayer(플레이어) 와 이야기할 통로 이름. 시험 중(CLASSPLAYER_TEST_SETTINGS)에는 따로 —
    시험용 탐색기가 사용자가 켜 둔 진짜 플레이어에 '재생'·'이름 바뀜' 을 보내지 않게 (2026-11-30 실제로 보냈음)."""
    test = "-Test" if os.environ.get("CLASSPLAYER_TEST_SETTINGS") else ""
    return "ClassPlayer-" + _user_tag() + test


def explorer_name() -> str:
    """통영상 탐색기 통로 이름. 시험 중(CLASSPLAYER_TEST_SETTINGS)에는 사용자의 탐색기와 섞이지 않게 따로."""
    test = "-Test" if os.environ.get("CLASSPLAYER_TEST_SETTINGS") else ""
    return "ClassPlayerExplorer-" + _user_tag() + test


def allow_foreground() -> None:
    """윈도우: 다른 프로세스(플레이어/탐색기)가 자기 창을 앞으로 가져올 수 있게 허락한다.

    윈도우는 뒤에 있던 프로그램이 스스로 앞으로 나오는 것을 막는다(작업 표시줄만 깜빡임). 지금 앞에 있는 쪽이
    AllowSetForegroundWindow(ASFW_ANY) 를 불러 두면 메시지를 받은 쪽이 activateWindow() 로 앞으로 나올 수 있다.
    """
    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
        except Exception:  # noqa: BLE001
            pass


def send_message(name: str, msg: dict, wait_ms: int = 500) -> bool:
    """통로에 JSON 한 줄을 보낸다 (잠깐 기다림 — 플레이어의 화면 그리기 쪽에서는 쓰지 말 것)."""
    from PySide6.QtNetwork import QLocalSocket
    sock = QLocalSocket()
    sock.connectToServer(name)
    if not sock.waitForConnected(wait_ms):
        return False
    allow_foreground()
    sock.write(json.dumps(msg, ensure_ascii=False).encode("utf-8") + b"\n")
    sock.flush()
    sock.waitForBytesWritten(1500)
    sock.disconnectFromServer()
    return True


def send_to_running(paths: list[str]) -> bool:
    """이미 켜진 ClassPlayer 가 있으면 파일을 넘기고 True (탐색기 '연결 프로그램' 이 창을 하나 더 띄우지 않게)."""
    return send_message(instance_name(), {"open": paths})


def self_command(*args: str) -> list[str]:
    """이 실행 파일(묶인 앱) 또는 개발 중인 파이썬으로 ClassPlayer 를 다시 띄우는 명령."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, "-m", "classplayer", *args]


def spawn_self(*args: str) -> subprocess.Popen | None:
    """ClassPlayer 를 새 프로세스로 띄운다 (탐색기 역할 또는 플레이어). 묶인 앱은 환경을 깨끗하게."""
    from classplayer.bootstrap import child_env
    env = child_env()
    if getattr(sys, "frozen", False):
        from classplayer.update_apply import clean_env
        env = child_env(clean_env())
    try:
        return subprocess.Popen(self_command(*args), env=env, close_fds=True, stdin=subprocess.DEVNULL,
                                cwd=os.path.expanduser("~"))
    except OSError as e:
        print(f"[ipc] 새 프로세스 실행 실패: {e}", file=sys.stderr)
        return None


class ExplorerLauncher(QObject):
    """플레이어 쪽: 통영상 탐색기를 연다. 메인 스레드를 막지 않는다 (재생 화면이 끊기지 않게).

    켜져 있으면 통로로 '이 폴더 보여 줘' 를 보내고, 없으면 새 프로세스로 띄운다. 띄우는 중(몇 초)에 다시 누르면
    새로 띄우지 않고 준비되면 마지막 요청을 보낸다.
    """

    SPAWN_GRACE = 12.0       # 띄운 뒤 이 시간 안에는 다시 띄우지 않고 기다린다 (첫 실행·백신 검사로 느린 PC)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._proc: subprocess.Popen | None = None
        self._spawned_at = 0.0
        self._pending: dict | None = None
        self._retry = QTimer(self)
        self._retry.setInterval(250)
        self._retry.timeout.connect(self._try_pending)
        self._sock = None
        self._spawn_busy = False
        self.last_error = ""

    def open(self, folder: str, select: str = "") -> None:
        msg = {"show": folder, "select": select, "parent": os.getpid()}
        self._pending = msg
        self._connect(msg, spawn_if_missing=True)

    def quit_hidden(self) -> None:
        """플레이어를 끌 때: 숨어 있는 탐색기는 끝내고, 보이는 탐색기는 그대로 둔다."""
        try:
            send_message(explorer_name(), {"quit_if_hidden": True}, wait_ms=200)
        except Exception:  # noqa: BLE001
            pass

    def _spawning(self) -> bool:
        import time
        if self._spawn_busy:
            return True
        return self._proc is not None and self._proc.poll() is None and time.time() - self._spawned_at < self.SPAWN_GRACE

    def _connect(self, msg: dict, spawn_if_missing: bool) -> None:
        from PySide6.QtNetwork import QLocalSocket
        if self._sock is not None:          # 앞의 연결 시도가 아직 진행 중 → 끝나면 _pending 을 보냄
            return
        sock = QLocalSocket(self)
        self._sock = sock

        def done() -> None:
            self._sock = None
            sock.deleteLater()

        def on_connected() -> None:
            allow_foreground()
            sock.write(json.dumps(self._pending or msg, ensure_ascii=False).encode("utf-8") + b"\n")
            sock.flush()
            self._pending = None
            self._retry.stop()
            sock.disconnectFromServer()
            QTimer.singleShot(0, done)

        def on_error(_err) -> None:
            QTimer.singleShot(0, done)
            if self._pending is None:
                return
            if self._spawning():
                self._retry.start()          # 막 띄운 탐색기가 준비될 때까지 다시 연결
            elif spawn_if_missing:
                self._spawn(self._pending)

        sock.connected.connect(on_connected)
        sock.errorOccurred.connect(on_error)
        sock.connectToServer(explorer_name())

    def _try_pending(self) -> None:
        if self._pending is None:
            self._retry.stop()
            return
        if not self._spawning():
            # 띄운 탐색기가 끝나 버렸거나 너무 오래 걸림 → 한 번 더 띄우기
            self._retry.stop()
            self._connect(self._pending, spawn_if_missing=True)
            return
        self._connect(self._pending, spawn_if_missing=False)

    def _spawn(self, msg: dict) -> None:
        import time
        args = ["--explorer", msg.get("show") or ""]
        if msg.get("select"):
            args += ["--select", msg["select"]]
        args += ["--parent", str(os.getpid())]
        allow_foreground()
        self._spawned_at = time.time()
        self._spawn_busy = True
        # 띄울 때 넘긴 인자로 이미 그 폴더를 연다 → 그 뒤에 또 누른 요청만 보내면 된다
        self._pending = None

        def work() -> None:
            # 프로세스 만들기(맥 실측 14~35ms)도 재생 화면 스레드에서 하지 않는다
            proc = spawn_self(*args)
            self._proc = proc
            self._spawn_busy = False
            if proc is None:
                self.last_error = "탐색기를 띄우지 못했습니다"
        import threading
        threading.Thread(target=work, name="cp-spawn-explorer", daemon=True).start()
