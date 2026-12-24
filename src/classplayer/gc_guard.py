"""파이썬 순환 GC 를 메인 스레드에서만 돌리기 (플레이어·통영상 탐색기 공용)."""
from __future__ import annotations

import time

from PySide6.QtCore import QObject, QTimer

SETTLE_MS = 3000          # 시작한 뒤 이만큼 지나면 그때까지 만든 것(창·메뉴·모듈)을 '오래 쓸 것'으로 치고 훑지 않는다


class MainThreadGC(QObject):
    """파이썬 순환 GC(쓰레기 수거)를 메인 스레드에서만 돌린다.

    자동 GC 는 아무 스레드에서나 시작된다. 2026-11-16 맥 크래시: 미리 받기 작업 스레드에서 GC 가 돌던 중,
    메인 스레드가 GIL 을 잠시 놓고 Qt 대화상자를 파괴하고 있어 반쯤 지워진 PySide 객체를 훑다 SIGSEGV.
    그래서 자동 GC 를 끄고 0.5초마다 메인 스레드에서 같은 기준(세대별 문턱)으로 직접 돌린다.

    수거가 길면 그 순간 영상 프레임이 밀린다. 프로그램이 떠 있는 동안 계속 쓰는 것(창·메뉴·모듈, 객체 수십만 개)을
    매번 훑지 않도록 시작 직후 한 번만 gc.freeze() 로 빼 둔다 (2026-12-24).
    """

    def __init__(self, parent: QObject) -> None:
        import gc
        super().__init__(parent)
        self._gc = gc
        self._threshold = gc.get_threshold()
        gc.disable()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._check)
        self._timer.start(500)
        self.longest_ms = 0.0              # 가장 오래 걸린 수거 (측정용)
        QTimer.singleShot(SETTLE_MS, lambda: self.settle())

    def settle(self) -> None:
        self._gc.collect()
        self._gc.freeze()
        self.longest_ms = 0.0

    def _check(self) -> None:
        gc = self._gc
        c0, c1, c2 = gc.get_count()
        t0, t1, t2 = self._threshold
        if c0 > t0:
            t = time.perf_counter()
            gc.collect(2 if c2 > t2 else 1 if c1 > t1 else 0)
            self.longest_ms = max(self.longest_ms, (time.perf_counter() - t) * 1000)
