"""받기·재생목록 창의 줄 썸네일: 파일은 '내 영상'과 같은 캐시(LibraryThumbs), 유튜브 링크는 유튜브 썸네일.

화면 스레드는 기다리지 않는다. 없으면 자리만 그려 두고 작업 스레드가 만든 뒤 ready 로 알린다.
"""
from __future__ import annotations

import os
import queue
import threading
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QStandardPaths, Signal
from PySide6.QtGui import QPixmap

from classplayer.bootstrap import AUDIO_EXTENSIONS, https_open
from classplayer.library.library import LibraryThumbs, badge_pixmap
from classplayer.youtube.common import is_url, youtube_video_id

_UA = "Mozilla/5.0"
MAX_YT = 600               # 유튜브 썸네일은 이만큼만 디스크에 둔다 (장당 약 10KB)


@dataclass(frozen=True)
class Info:
    jpg: str = ""
    dur: float = 0.0
    sph: bool = False
    audio: bool = False
    missing: bool = False       # 파일이 없어졌음 (옮김·지움·드라이브 연결 안 됨)


class ThumbService(QObject):
    ready = Signal(str)                    # 대상(파일 경로·링크)
    _got = Signal(str, object)

    def __init__(self, files: LibraryThumbs, parent=None) -> None:
        super().__init__(parent)
        self._files = files
        self._info: dict[str, Info] = {}
        self._asked: set[str] = set()
        self._pix: OrderedDict[str, QPixmap] = OrderedDict()
        self._q_file: queue.SimpleQueue[str] = queue.SimpleQueue()
        self._q_net: queue.SimpleQueue[str] = queue.SimpleQueue()
        self._started = False
        base = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation) or "/tmp")
        self._yt_dir = base / "ytthumbs"
        self._got.connect(self._on_got)

    # ------------------------------------------------------------------ 화면 스레드
    def info(self, target: str) -> Info | None:
        """알고 있으면 바로, 모르면 None 을 주고 뒤에서 알아본다."""
        got = self._info.get(target)
        if got is None and target and target not in self._asked:
            self._asked.add(target)
            self._start()
            (self._q_net if is_url(target) else self._q_file).put(target)
        return got

    def pixmap(self, target: str) -> QPixmap:
        pm = self._pix.get(target)
        if pm is not None:
            self._pix.move_to_end(target)
            return pm
        i = self.info(target)
        audio = i.audio if i else Path(target).suffix.lower() in AUDIO_EXTENSIONS and not is_url(target)
        pm = badge_pixmap(i.jpg if i else "", i.dur if i else 0.0, bool(i and i.sph), audio)
        self._pix[target] = pm
        while len(self._pix) > 300:
            self._pix.popitem(last=False)
        return pm

    def forget(self, target: str) -> None:
        """파일이 새로 생기거나 바뀌었을 때 다시 알아보게."""
        self._info.pop(target, None)
        self._pix.pop(target, None)
        self._asked.discard(target)

    def _on_got(self, target: str, info: object) -> None:
        self._info[target] = info  # type: ignore[assignment]
        self._pix.pop(target, None)
        self.ready.emit(target)

    # ------------------------------------------------------------------ 작업 스레드
    def _start(self) -> None:
        if self._started:
            return
        self._started = True
        threading.Thread(target=self._work, args=(self._q_file, self._file), daemon=True).start()
        for _ in range(2):
            threading.Thread(target=self._work, args=(self._q_net, self._net), daemon=True).start()

    def _work(self, q: queue.SimpleQueue, fn) -> None:
        while True:
            t = q.get()
            try:
                info = fn(t)
            except Exception:  # noqa: BLE001
                info = Info()
            try:
                self._got.emit(t, info)
            except RuntimeError:           # 앱이 끝나는 중
                return

    def _file(self, path: str) -> Info:
        audio = Path(path).suffix.lower() in AUDIO_EXTENSIONS
        if not os.path.exists(path):
            return Info(audio=audio, missing=True)
        r = self._files.make(path)
        return Info(r[0], r[1], r[2], audio) if r else Info(audio=audio)

    def _net(self, url: str) -> Info:
        vid = youtube_video_id(url)
        if not vid:
            return Info()
        jpg = self._yt_dir / f"{vid}.jpg"
        if not jpg.exists():
            self._yt_dir.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg", headers={"User-Agent": _UA})
            with https_open(req, timeout=10) as resp:
                data = resp.read()
            tmp = jpg.with_suffix(f".{threading.get_ident()}.tmp")
            tmp.write_bytes(data)
            tmp.replace(jpg)
            self._trim()
        return Info(str(jpg))

    def _trim(self) -> None:
        files = sorted(self._yt_dir.glob("*.jpg"), key=lambda f: f.stat().st_mtime)
        for f in files[:-MAX_YT] if len(files) > MAX_YT else []:
            f.unlink(missing_ok=True)
