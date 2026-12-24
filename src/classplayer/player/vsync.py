"""모니터가 화면을 새로 그리는 순간(주사)을 알려 주는 시계.

왜 따로 두나 (2026-12-24 맥 실측): 전에는 Qt 의 '화면 교체 끝'(frameSwapped)을 박자로 썼는데, 맥에서는 이 신호가
모니터 박자에 묶여 있지 않아 쓸 수 없었고, 박자를 이어 가려고 같은 장면도 매번 다시 그려야 했다. 운영체제가 주는
주사 시각을 직접 받으면 ① 영상 프레임이 모니터 박자에 맞춰 나가고 ② 같은 장면은 다시 그리지 않아도 된다.

맥: CoreVideo CVDisplayLink (창이 있는 모니터). 윈도우: DwmFlush — 화면 합성기(DWM)가 한 번 합성할 때까지 기다린다.
콜백은 다른 스레드에서 불린다. stop() 이 돌아온 뒤에는 콜백이 다시 불리지 않는다.
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from collections import deque
from typing import Callable

RATE_WINDOW = 60          # 주사율을 재는 데 쓰는 최근 주사 수


def measured_rate(times: list[float]) -> float:
    """주사 시각들 → 실제 주사율(Hz). 가운데 간격을 써서 한두 번 놓친 주사에 흔들리지 않는다. 못 재면 0."""
    gaps = sorted(b - a for a, b in zip(times, times[1:]) if b > a)
    if len(gaps) < 10:
        return 0.0
    mid = gaps[len(gaps) // 2]
    near = [g for g in gaps if abs(g - mid) < 0.25 * mid]      # 놓친 주사(간격 2배)는 빼고 평균
    return len(near) / sum(near)


def swap_interval(platform: str = sys.platform) -> int:
    """화면 넘길 때 모니터를 기다릴지 (1 = 기다림).

    맥은 0: 창 합성기가 언제나 완성된 화면만 내보내 찢어짐이 없고, 기다리면 넘기는 때가 1~7ms 로 흩어져 옆 주사로
    밀렸다(2026-12-24 실측: 4K 30fps 가 제 박자에 실린 비율 66~79% → 92~94%).
    윈도우는 1: 전체화면에서 드라이버가 합성기를 건너뛰면 찢어질 수 있다.
    """
    env = os.environ.get("CLASSPLAYER_SWAP_INTERVAL")
    if env is not None:
        return int(env)
    return 0 if platform == "darwin" else 1


class DisplayClock:
    """주사마다 on_tick() 을 부른다. 시작하지 못하면 start() 가 False → 부르는 쪽이 다른 방법을 쓴다."""

    name = ""

    def __init__(self, on_tick: Callable[[], None]) -> None:
        self._on_tick: Callable[[], None] | None = on_tick
        self._lock = threading.Lock()
        self._times: deque[float] = deque(maxlen=RATE_WINDOW)
        self._last = self._t_start = 0.0      # 마지막 신호 / 켠 시각
        self.running = False

    def _tick(self) -> None:
        with self._lock:                 # stop() 과 겹치지 않게 (렌더 컨텍스트를 지운 뒤 부르면 죽는다)
            if self.running and self._on_tick is not None:
                self._last = time.perf_counter()
                self._times.append(self._last)
                self._on_tick()

    def rate(self) -> float:
        return measured_rate(list(self._times))

    def start(self) -> bool:
        raise NotImplementedError

    def stalled(self, secs: float = 0.6) -> bool:
        """켜져 있는데 신호가 끊겼는지 (모니터가 꺼졌다 켜지거나 바뀌면 신호가 멈춘 채로 남을 수 있다)."""
        return self.running and time.perf_counter() - max(self._last, self._t_start) > secs

    def stop(self) -> None:
        with self._lock:
            self.running = False
            self._times.clear()

    def set_position(self, x: int, y: int) -> None:
        """창이 있는 곳 (여러 모니터 가운데 어느 모니터의 박자를 쓸지)."""

    def close(self) -> None:
        self.stop()
        self._on_tick = None


class MacDisplayClock(DisplayClock):
    name = "CVDisplayLink"

    def __init__(self, on_tick: Callable[[], None]) -> None:
        super().__init__(on_tick)
        cv = ctypes.CDLL("/System/Library/Frameworks/CoreVideo.framework/CoreVideo")
        self._cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        p = ctypes.c_void_p
        cb_type = ctypes.CFUNCTYPE(ctypes.c_int32, p, p, p, ctypes.c_uint64, p, p)
        cv.CVDisplayLinkCreateWithActiveCGDisplays.argtypes = [ctypes.POINTER(p)]
        cv.CVDisplayLinkSetOutputCallback.argtypes = [p, cb_type, p]
        cv.CVDisplayLinkSetCurrentCGDisplay.argtypes = [p, ctypes.c_uint32]
        for f in (cv.CVDisplayLinkStart, cv.CVDisplayLinkStop, cv.CVDisplayLinkRelease):
            f.argtypes = [p]
        cv.CVDisplayLinkRelease.restype = None
        self._cv = cv
        self._link = p()
        self._display = 0
        if cv.CVDisplayLinkCreateWithActiveCGDisplays(ctypes.byref(self._link)) != 0 or not self._link:
            raise OSError("CVDisplayLink 를 만들지 못함")

        def cb(*_args) -> int:
            try:
                self._tick()
            except Exception:  # noqa: BLE001
                pass
            return 0
        self._cb = cb_type(cb)               # 파이썬이 지우지 않게 잡아 둔다
        if cv.CVDisplayLinkSetOutputCallback(self._link, self._cb, None) != 0:
            raise OSError("CVDisplayLink 콜백을 달지 못함")

    def start(self) -> bool:
        if self.running:
            return True
        self.running = True
        self._t_start = time.perf_counter()
        if self._cv.CVDisplayLinkStart(self._link) != 0:
            self.running = False
        return self.running

    def stop(self) -> None:
        was = self.running
        super().stop()
        if was:
            self._cv.CVDisplayLinkStop(self._link)

    def set_position(self, x: int, y: int) -> None:
        class CGPoint(ctypes.Structure):
            _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]
        f = self._cg.CGGetDisplaysWithPoint
        f.argtypes = [CGPoint, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32)]
        did, n = ctypes.c_uint32(), ctypes.c_uint32()
        if f(CGPoint(float(x), float(y)), 1, ctypes.byref(did), ctypes.byref(n)) == 0 and n.value \
                and did.value != self._display:
            if self._cv.CVDisplayLinkSetCurrentCGDisplay(self._link, did.value) == 0:
                self._display = did.value
                self._times.clear()

    def close(self) -> None:
        super().close()
        if self._link:
            self._cv.CVDisplayLinkRelease(self._link)
            self._link = ctypes.c_void_p()


class WinDisplayClock(DisplayClock):
    name = "DwmFlush"

    def __init__(self, on_tick: Callable[[], None]) -> None:
        super().__init__(on_tick)
        self._flush = ctypes.WinDLL("dwmapi").DwmFlush          # type: ignore[attr-defined]
        self._flush.restype = ctypes.c_long
        self._thread: threading.Thread | None = None
        self._works = False

    def start(self) -> bool:
        if self.running:
            return True
        if not self._works:
            if self._flush() != 0:                # 화면 합성을 안 쓰는 환경
                return False
            self._works = True
        self.running = True
        self._t_start = time.perf_counter()
        self._thread = threading.Thread(target=self._loop, name="display-clock", daemon=True)
        self._thread.start()
        return True

    def _loop(self) -> None:
        me = threading.current_thread()
        try:                                       # 다른 스레드에 밀려 주사를 놓치지 않게
            k = ctypes.WinDLL("kernel32")          # type: ignore[attr-defined]
            k.GetCurrentThread.restype = ctypes.c_void_p
            k.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
            k.SetThreadPriority(k.GetCurrentThread(), 2)       # THREAD_PRIORITY_HIGHEST
        except Exception:  # noqa: BLE001
            pass
        while self.running and self._thread is me:
            t = time.perf_counter()
            if self._flush() != 0 or time.perf_counter() - t < 0.0005:
                time.sleep(0.004)                  # 기다리지 않고 돌아오면(화면 꺼짐 등) 헛돌지 않게
            self._tick()

    def stop(self) -> None:
        super().stop()
        t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(0.3)


def create_clock(on_tick: Callable[[], None], platform: str = sys.platform) -> DisplayClock | None:
    """이 컴퓨터의 주사 시계. 쓸 수 없으면 None."""
    try:
        if platform == "darwin":
            return MacDisplayClock(on_tick)
        if platform.startswith("win"):
            return WinDisplayClock(on_tick)
    except Exception:  # noqa: BLE001
        pass
    return None
