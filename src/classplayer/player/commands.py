"""mpv 에 시키는 일을 순서대로 처리하는 전용 스레드.

왜 필요한가 (2026-12-24 실측): mpv 함수를 화면(메인) 스레드에서 바로 부르면 서로 기다리는 순간이 생긴다.
화면 스레드는 mpv 의 대답을, mpv 는 화면 스레드가 프레임을 그려 주기를 기다리다 0.2초씩 시간 초과로 풀려난다.
영상을 옮기거나 새로 열 때 겹치면 0.2~0.8초씩 멈췄다. 그래서 mpv 에 시키는 일은 이 스레드가 맡고,
화면 스레드는 mpv 가 알려 준 값(MpvWidget.property 의 기억)만 읽는다. 순서는 시킨 차례대로 지켜진다.
"""
from __future__ import annotations

import queue
import threading
from typing import Callable


class CommandThread:
    def __init__(self, on_error: Callable[[Exception], None]) -> None:
        self._q: queue.SimpleQueue = queue.SimpleQueue()
        self._on_error = on_error
        self._closed = False
        self._thread = threading.Thread(target=self._loop, name="mpv-commands", daemon=True)
        self._thread.start()

    def do(self, fn: Callable[[], object], quiet: bool = False) -> None:
        """차례가 오면 fn() 을 부른다. 기다리지 않는다. quiet: 실패해도 알리지 않음."""
        if not self._closed:
            self._q.put((fn, quiet))

    def _loop(self) -> None:
        while True:
            item = self._q.get()
            if item is None or self._closed:
                return
            fn, quiet = item
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                if not quiet and not self._closed:
                    self._on_error(e)

    def flush(self, timeout: float = 5.0) -> bool:
        """지금까지 시킨 일이 끝날 때까지 기다린다 (시험용. 화면 스레드에서 재생 중에는 부르지 말 것)."""
        ev = threading.Event()
        self.do(ev.set)
        return ev.wait(timeout)

    def close(self, timeout: float = 1.5) -> None:
        """남은 일은 버리고 끝낸다. mpv 를 닫기 전에 불러야 닫힌 핸들을 쓰지 않는다."""
        self._closed = True
        self._q.put(None)
        if threading.current_thread() is not self._thread:
            self._thread.join(timeout)
