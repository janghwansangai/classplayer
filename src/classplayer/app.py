"""ClassPlayer 메인 창."""
from __future__ import annotations

import datetime as _dt
import os
import sys
import threading
import time
from pathlib import Path

import math
import urllib.parse

from PySide6.QtCore import QEvent, QObject, QPoint, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QAction, QActionGroup, QCloseEvent, QColor, QDesktopServices, QDragEnterEvent, QDropEvent,
                           QIcon, QKeySequence, QPainter, QPen, QPixmap, QSurfaceFormat)
from PySide6.QtWidgets import (QAbstractSpinBox, QButtonGroup, QFrame, QApplication, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QDockWidget, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QProgressDialog, QPushButton,
                               QRadioButton, QScrollArea, QSizePolicy, QStackedWidget, QTextEdit, QToolBar, QToolButton,
                               QVBoxLayout, QWidget)

from classplayer import __version__, bootstrap, ipc
from classplayer.gc_guard import MainThreadGC
from classplayer.bootstrap import APP_NAME, AUDIO_EXTENSIONS, MEDIA_EXTENSIONS
from classplayer.record import LocalRecordJob, LocalRecordRequest, make_url_record_job
from classplayer.ui import icons
from classplayer.library.autodownload import (LIKED_URL, WATCH_LATER_URL, AutoDownloader, AutoDownloadStore, Source,
                                              is_playlist_url, playlist_url)
from classplayer.ui.autodownload_panel import AutoDownloadPanel, LikedDialog
from classplayer.ui.edge_panel import EDGES, EdgePanel
from classplayer.ui.legal import DOWNLOAD_SITE, NOTICE_VERSION, AboutDialog, LicenseDialog, NoticeDialog
from classplayer.ui.music_view import MusicView
from classplayer.ui.stitch_dialog import StitchDialog
from classplayer.ui.playlist_panel import PlaylistPanel
from classplayer.library.playlist import PlaylistStore
from classplayer.vr.stitch import StitchParams, auto_align, grab_frames, identify_camera
from classplayer.updater import RELEASES_PAGE, Updater, can_self_install, is_newer
from classplayer.library.library import LibraryPanel
from classplayer.player.controls import ControlBar
from classplayer.player.cloud_stream import can_fetch_whole_fast, cloud_plan, fetch_whole_fast
from classplayer.player.mpv_widget import MpvWidget
from classplayer.player.thumbnails import ThumbnailProvider
from classplayer.player.controls import fmt_time
from classplayer.settings import Settings
from classplayer.ui.theme import AMBER, QSS, apply_palette
from classplayer.youtube.common import is_url, is_youtube_url, start_seconds, youtube_video_id
from classplayer.youtube.download import PRESETS, DownloadJob, DownloadRequest
from classplayer.youtube.probe import probe_spherical
from classplayer.youtube.search import YouTubeSearcher, fmt_views
from classplayer.youtube.sponsorblock import SponsorSkipper
from classplayer.youtube.stream import StreamResolver

HELP_TEXT = """\
Space  재생/일시정지        ←/→  10초 이동 (Shift: 60초)
↑/↓    볼륨                M     음소거
F      전체화면 (Esc 해제)  더블클릭 전체화면
3      360도 모드 켜기/끄기  R     시점 초기화
360도 모드: 드래그로 둘러보기, 휠/핀치로 확대
S      자막 전환            A     오디오 트랙 전환
[ / ]  재생 속도            , / . 한 프레임 이동
⌘L     링크 입력창          ⌘F    라이브러리 검색
⌘O     파일 열기            ⌘D    다운로드
⌘E     통영상 탐색기 (폴더를 썸네일로, Space 크게 보기)
⌘R     녹화·녹음            I / O 녹화 구간 시작 / 끝을 지금 위치로
⌘B     소리만 재생            N / P 재생목록 다음 / 이전 영상
⌘T     반복 바꾸기 (안 함 → 한 곡 반복 → 목록 반복)
"""


# ====================================================================== 다운로드 UI
class DownloadDialog(QDialog):
    def __init__(self, url: str, settings: Settings, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("유튜브 영상 다운로드")
        self.setMinimumWidth(560)
        self.settings = settings

        self.url = QLineEdit(url)
        self.url.setPlaceholderText("https://www.youtube.com/watch?v=...")
        self.preset = QComboBox()
        for p in PRESETS:
            self.preset.addItem(p.label, p.key)
        idx = self.preset.findData(settings.download_preset)
        self.preset.setCurrentIndex(max(0, idx))
        self.subs = QCheckBox("자막 함께 저장 (한국어, 영어, 자동 생성 포함)")
        self.subs.setChecked(settings.download_subtitles)
        self.sponsor = QCheckBox("협찬/자체 홍보 구간 잘라내기 (SponsorBlock)")
        self.sponsor.setChecked(settings.download_remove_sponsors)
        self.playlist = QCheckBox("재생목록 링크면 전체 받기")
        self.folder = QLineEdit(settings.download_dir)
        browse = QPushButton("찾아보기…")
        browse.clicked.connect(self._browse)
        fl = QHBoxLayout()
        fl.addWidget(self.folder, 1)
        fl.addWidget(browse)

        form = QFormLayout()
        form.addRow("링크", self.url)
        form.addRow("화질/형식", self.preset)
        form.addRow("", self.subs)
        form.addRow("", self.sponsor)
        form.addRow("", self.playlist)
        form.addRow("저장 폴더", fl)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("다운로드 시작")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("취소")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(QLabel("<small>1080p MP4는 어떤 기기에서도 열립니다. 360도 영상이나 4K 이상이 필요하면 '최고 화질'을 고르세요.</small>"))
        lay.addWidget(buttons)

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "저장 폴더", self.folder.text())
        if d:
            self.folder.setText(d)

    def request(self, ffmpeg: str | None, js_runtime: str | None) -> DownloadRequest:
        self.settings.download_preset = self.preset.currentData()
        self.settings.download_subtitles = self.subs.isChecked()
        self.settings.download_remove_sponsors = self.sponsor.isChecked()
        self.settings.download_dir = self.folder.text().strip()
        return DownloadRequest(
            url=self.url.text().strip(), out_dir=self.folder.text().strip(), preset=self.preset.currentData(),
            subtitles=self.subs.isChecked(), remove_sponsors=self.sponsor.isChecked(),
            playlist=self.playlist.isChecked(), ffmpeg_path=ffmpeg, js_runtime=js_runtime,
        )


def _dot_icon(color: str) -> QIcon:
    pm = QPixmap(16, 16)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(4, 4, 8, 8)
    p.end()
    return QIcon(pm)


def find_proxy_file(path: str) -> str | None:
    """360 카메라 원본 옆의 저해상도 미리보기 파일.

    Insta360: VID_20260410_010215_00_054.insv → LRV_20260410_010215_01_054.lrv (가운데 번호는 다를 수 있음)
    DJI Osmo/Avata 360: DJI_..._D.OSV → 같은 이름의 .LRF
    """
    import re as _re
    p = Path(path)
    try:
        names = {n.lower(): n for n in os.listdir(p.parent)}
    except OSError:
        return None
    stem = p.stem
    if p.suffix.lower() in (".osv", ".mp4", ".mov"):
        n = names.get(stem.lower() + ".lrf")
        if n:
            return str(p.parent / n)
    m = _re.match(r"(?i)VID_(\d{8}_\d{6})_\d+_(\d+)$", stem)
    if m:
        pat = _re.compile(rf"(?i)lrv_{m.group(1)}_\d+_{m.group(2)}\.(lrv|mp4)$")
        for low, n in names.items():
            if pat.match(low):
                return str(p.parent / n)
    return None


def reveal_in_folder(path: str) -> None:
    """파일이 있는 폴더를 열고 그 파일을 선택해 보여 준다 (Finder / 탐색기)."""
    import subprocess
    p = Path(path)
    try:
        if sys.platform == "darwin" and p.exists():
            subprocess.Popen(["open", "-R", str(p)])
            return
        if sys.platform.startswith("win") and p.exists():
            subprocess.Popen(["explorer", "/select,", str(p)])
            return
    except Exception:  # noqa: BLE001
        pass
    folder = p if p.is_dir() else p.parent
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


class ElideLabel(QLabel):
    """창 폭보다 긴 글은 끝을 '…'로 줄여 보여 주는 라벨 (전체 글은 툴팁). 패널 폭을 밀어내지 않는다."""

    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__(parent)
        self._full = ""
        self.setMinimumWidth(10)
        from PySide6.QtWidgets import QSizePolicy
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802
        self._full = text or ""
        self.setToolTip(self._full)
        self._update()

    def full_text(self) -> str:
        return self._full

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._update()

    def _update(self) -> None:
        w = max(10, self.width())
        super().setText(self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, w))


class DownloadItem(QWidget):
    play_requested = Signal(str)

    def __init__(self, job: DownloadJob, parent=None) -> None:
        super().__init__(parent)
        self.job = job
        self.title = ElideLabel(getattr(job, "display", "") or job.req.url)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.status = ElideLabel("대기 중")
        self.status.setObjectName("muted")
        self.btn = QToolButton()
        self.btn.setText("취소")
        self.btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn.clicked.connect(self._on_btn)
        self.btn_folder = QToolButton()
        self.btn_folder.setText("폴더")
        self.btn_folder.setToolTip("저장한 파일을 폴더에서 보기")
        self.btn_folder.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_folder.clicked.connect(lambda: reveal_in_folder(self._path))
        self.btn_folder.hide()
        row = QHBoxLayout()
        row.addWidget(self.bar, 1)
        row.addWidget(self.btn)
        row.addWidget(self.btn_folder)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.addWidget(self.title)
        lay.addLayout(row)
        lay.addWidget(self.status)
        self.setStyleSheet("DownloadItem { border-bottom: 1px solid #2a2b31; }")
        job.title_known.connect(self.title.setText)
        job.progress.connect(self._on_progress)
        job.finished.connect(self._on_finished)
        job.failed.connect(self._on_failed)
        import time as _t
        self._t0 = _t.time()
        self._last_text = ""
        self.bar.setRange(0, 0)          # 진행률을 모를 때는 움직이는 막대
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self.status.setText("시작하는 중…")
        self._path = ""

    def _tick(self) -> None:
        import time as _t
        sec = int(_t.time() - self._t0)
        kind = "녹음" if "녹음" in (self.title.full_text() or "") else ("녹화" if "녹화" in (self.title.full_text() or "") else "받기")
        msg = self._last_text if self._last_text and "0%" not in self._last_text else f"{kind} 진행 중"
        self.status.setText(f"{msg} · {sec // 60}:{sec % 60:02d} 경과")

    def _on_progress(self, frac: float, text: str) -> None:
        self._last_text = text
        if frac > 0.001:
            if self.bar.maximum() == 0:
                self.bar.setRange(0, 1000)
            self.bar.setValue(int(frac * 1000))
        self._tick()

    def _on_finished(self, path: str) -> None:
        self._timer.stop()
        self.bar.setRange(0, 1000)
        self._path = path
        if path:
            self.bar.setValue(1000)
            self.status.setText("완료: " + Path(path).name)
            self.btn.setText("재생")
            self.btn_folder.show()
        else:
            self.btn.setText("닫기")

    def _on_failed(self, msg: str) -> None:
        self._timer.stop()
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.status.setStyleSheet("color: #f87171;")
        self.status.setText("실패: " + msg)

    def _on_btn(self) -> None:
        if self.job.is_running():
            self.job.cancel()
            self.status.setText("취소하는 중...")
        elif self._path:
            self.play_requested.emit(self._path)
        else:
            self.setParent(None)
            self.deleteLater()


class DownloadPanel(QWidget):
    play_requested = Signal(str)
    job_finished = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._jobs: list = []
        self.setObjectName("downloads")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.inner = QWidget()
        self.inner_lay = QVBoxLayout(self.inner)
        self.inner_lay.setContentsMargins(0, 0, 0, 0)
        self.inner_lay.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self.inner)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        self.log.setPlaceholderText("아직 기록이 없습니다")
        self.log.setMaximumHeight(140)
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.log.setMinimumWidth(10)
        self.log.setToolTip("유튜브 내려받기 프로그램(yt-dlp)이 남기는 진행 기록입니다.\n"
                            "오류처럼 보이는 영어 문구가 있어도 위 목록에 '완료'로 나오면 정상입니다.\n"
                            "문제가 생겼을 때 오류 신고에 이 내용을 붙여 주면 도움이 됩니다.")
        self.log.hide()      # 평소에는 접어 둔다 (오류처럼 보여 헷갈림)
        # 기록 상자 제목 줄: 무엇인지 알려 주고 접고 펼 수 있게
        self.log_toggle = QToolButton()
        self.log_toggle.setToolTip("유튜브 내려받기 도구(yt-dlp)의 진행 기록을 펼치거나 접습니다. 문제가 있을 때만 보면 됩니다")
        self.log_toggle.setCheckable(True)
        self.log_toggle.setAutoRaise(True)
        self.log_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.log_toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.log_toggle.toggled.connect(self._toggle_log)
        log_help = QLabel("내려받기 진행 기록 · 문제 있을 때만 보세요")
        log_help.setObjectName("muted")
        log_help.setWordWrap(True)
        head = QHBoxLayout()
        head.setContentsMargins(8, 4, 8, 0)
        head.addWidget(self.log_toggle)
        head.addWidget(log_help, 1)
        self._toggle_log(False)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(scroll, 1)
        lay.addLayout(head)
        lay.addWidget(self.log)

    def _toggle_log(self, on: bool) -> None:
        self.log.setVisible(on)
        self.log_toggle.setText(("▾" if on else "▸") + " 작업 기록")

    def add_job(self, job: DownloadJob) -> None:
        self._jobs.append(job)
        item = DownloadItem(job)
        item.play_requested.connect(self.play_requested)
        job.log.connect(self.log.appendPlainText)
        job.finished.connect(self.job_finished)
        self.inner_lay.insertWidget(self.inner_lay.count() - 1, item)
        job.start()

    def cancel_all(self) -> None:
        for j in self._jobs:
            if j.is_running():
                j.cancel()

    def has_running(self) -> bool:
        return any(j.is_running() for j in self._jobs)


class _ProbeNotifier(QObject):
    result = Signal(str, object)


class _CloudNotifier(QObject):
    fetched = Signal(str, bool, float, str)     # 경로, 성공, 걸린 초, 오류


class _CoverNotifier(QObject):
    ready = Signal(str, bytes)      # 대상(파일/링크), 표지 그림 바이트


class _StitchNotifier(QObject):
    camera = Signal(str, object, bool)          # 경로, CameraInfo, 두 스트림 여부
    aligned = Signal(str, object, float, float, bool)  # 경로, StitchParams, 처음 오차, 최종 오차, 사용자가 누름
    failed = Signal(str, str)


class SeekPreview(QFrame):
    """슬라이더 위에 뜨는 썸네일 + 시간 말풍선."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setStyleSheet("QFrame { background: #101114; border: 1px solid #3a3b44; border-radius: 9px; }"
                           "QLabel { color: white; border: none; }")
        self.img = QLabel()
        self.img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img.setFixedSize(224, 126)
        self.time = QLabel("00:00")
        self.time.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.time.setStyleSheet("font-size: 15px; font-weight: 600;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)
        self.note = QLabel("")       # 미리보기를 쓰지 않는 까닭 (고화질 영상 등)
        self.note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.note.setWordWrap(True)
        self.note.setFixedWidth(200)
        self.note.setStyleSheet("color: #8b8e99; font-size: 11px;")
        self.note.hide()
        lay.addWidget(self.img)
        lay.addWidget(self.time)
        lay.addWidget(self.note)

    def show_at(self, pm, t: float, anchor: QPoint, has_source: bool = True, note: str = "") -> None:
        self.time.setText(fmt_time(t))
        self.note.setVisible(bool(note) and (pm is None or pm.isNull()))
        self.note.setText(note)
        if pm is not None and not pm.isNull():
            self.img.setPixmap(pm.scaled(self.img.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation))
            self.img.show()
        elif has_source:
            self.img.clear()
            self.img.setText("미리보기 불러오는 중…")
            self.img.setStyleSheet("color: #8b8e99; font-size: 12px;")
            self.img.show()
        else:
            self.img.clear()
            self.img.hide()      # 미리보기 재료가 없으면 시간만
        self.adjustSize()
        x = anchor.x() - self.width() // 2
        y = anchor.y() - self.height() - 10
        self.move(x, y)
        if not self.isVisible():
            self.show()


class Toast(QFrame):
    """영상 위 상단 중앙에 잠깐 뜨는 안내. 버튼 하나를 붙일 수 있다."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("Toast { background: #101114; border: 1px solid #3a3b44; border-radius: 10px; }")
        self.label = QLabel("")
        self.label.setStyleSheet("color: #e7e8ec; font-size: 13px; border: none; background: transparent;")
        self.btn = QPushButton("")
        self.btn.setObjectName("toastbtn")
        # 알림 창 스타일이 앱 테마를 덮어쓰므로 버튼 색을 직접 지정 (어두운 바탕에서도 잘 보이게)
        self.btn.setStyleSheet("QPushButton { background: #f59e0b; color: #1b1206; font-weight: 700; border: none;"
                               " border-radius: 8px; min-height: 28px; padding: 0 12px; }"
                               "QPushButton:hover { background: #fbbf24; }")
        self.btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn.hide()
        self.btn2 = QPushButton("")       # 두 번째(보조) 버튼: 테두리만
        self.btn2.setStyleSheet("QPushButton { background: transparent; color: #e7e8ec; font-weight: 600;"
                                " border: 1px solid #4a4b55; border-radius: 8px; min-height: 28px; padding: 0 12px; }"
                                "QPushButton:hover { border-color: #f59e0b; color: #fbbf24; }")
        self.btn2.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn2.hide()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(12)
        lay.addWidget(self.label)
        lay.addWidget(self.btn)
        lay.addWidget(self.btn2)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self._cb = None
        self._cb2 = None
        self.btn.clicked.connect(lambda: self._on_btn(self._cb))
        self.btn2.clicked.connect(lambda: self._on_btn(self._cb2))
        self.hide()

    def _on_btn(self, cb) -> None:
        self.hide()
        if cb:
            cb()

    def show_message(self, text: str, msec: int = 3500, button: str = "", callback=None,
                     button2: str = "", callback2=None) -> None:
        self.label.setText(text)
        self._cb, self._cb2 = callback, callback2
        for b, t in ((self.btn, button), (self.btn2, button2)):
            b.setText(t)
            b.setVisible(bool(t))
        self.adjustSize()
        par = self.parentWidget()
        if par:
            self.move((par.width() - self.width()) // 2, 24)
        self.show()
        self.raise_()
        self._timer.start(msec)


class ClipboardBanner(QFrame):
    """클립보드에 유튜브 링크가 있을 때 위쪽에 뜨는 한 줄 안내."""

    play_clicked = Signal(str)
    download_clicked = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.url = ""
        self.setObjectName("banner")
        self.label = QLabel("")
        b_play = QPushButton("바로 재생")
        b_play.setToolTip("복사해 둔 유튜브 링크를 광고 없이 바로 재생합니다")
        b_play.setObjectName("primary")
        b_dl = QPushButton("다운로드")
        b_dl.setToolTip("복사해 둔 링크의 영상을 수업 전에 파일로 받아 둡니다")
        b_close = QToolButton()
        b_close.setText("✕")
        b_close.setToolTip("이 안내 닫기")
        b_close.setAutoRaise(True)
        for b in (b_play, b_dl, b_close):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b_play.clicked.connect(lambda: self.play_clicked.emit(self.url))
        b_dl.clicked.connect(lambda: self.download_clicked.emit(self.url))
        b_close.clicked.connect(self.hide)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 6, 4)
        lay.addWidget(self.label, 1)
        lay.addWidget(b_play)
        lay.addWidget(b_dl)
        lay.addWidget(b_close)
        self.hide()

    def offer(self, url: str) -> None:
        self.url = url
        short = url if len(url) < 70 else url[:67] + "…"
        self.label.setText(f"복사해 둔 유튜브 링크가 있습니다: {short}")
        self.show()


class SearchPanel(QFrame):
    """링크 입력칸 아래에 뜨는 유튜브 검색 결과. 누르면 재생, 오른쪽 클릭으로 미리 받기·링크 복사."""

    play_requested = Signal(str, str)        # url, 제목
    download_requested = Signal(str)
    playlist_add_requested = Signal(str, str)   # url, 제목
    queue_requested = Signal(list)               # [(url, 제목)] → 자동 받기 목록에 담기
    closed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("searchpanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.head = QLabel("")
        self.head.setObjectName("muted")
        b_close = QToolButton()
        b_close.setText("✕")
        b_close.setAutoRaise(True)
        b_close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b_close.setToolTip("닫기 (Esc)")
        b_close.clicked.connect(self.close_panel)
        top = QHBoxLayout()
        top.setContentsMargins(4, 0, 0, 0)
        top.addWidget(self.head, 1)
        top.addWidget(b_close)
        from PySide6.QtWidgets import QListWidget
        self.list = QListWidget()
        self.list.setToolTip("누르면 재생 · ↑↓로 고르고 Enter · 오른쪽 클릭: 미리 받기·재생목록에 추가·받을 목록에 담기·링크 복사")
        self.list.setObjectName("searchlist")
        self.list.setIconSize(QSize(128, 72))
        self.list.setSpacing(2)
        self.list.setUniformItemSizes(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.itemClicked.connect(self._activate)
        self.list.itemActivated.connect(self._activate)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        self.list.installEventFilter(self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(6)
        lay.addLayout(top)
        lay.addWidget(self.list, 1)
        self._items: dict[str, object] = {}
        self.hide()

    def show_loading(self, query: str) -> None:
        self.head.setText(f"‘{query}’ 유튜브에서 찾는 중…")
        self.list.clear()
        self._items.clear()
        self.show()
        self.raise_()

    def show_error(self, query: str, msg: str) -> None:
        self.head.setText(f"‘{query}’ 검색에 실패했습니다: {msg}")

    def show_results(self, query: str, results: list) -> None:
        from PySide6.QtWidgets import QListWidgetItem
        self.list.clear()
        self._items.clear()
        self.head.setText(f"‘{query}’ 유튜브 검색 결과 {len(results)}개 · 누르면 재생, 오른쪽 클릭은 미리 받기"
                          if results else f"‘{query}’ 검색 결과가 없습니다")
        ph = icons.pixmap("play", "#5b5e69", 22)
        for r in results:
            meta = " · ".join(x for x in (r.channel, "실시간" if r.is_live else (fmt_time(r.duration) if r.duration else ""),
                                          fmt_views(r.views)) if x)
            it = QListWidgetItem(QIcon(ph), f"{r.title}\n{meta}")
            it.setData(Qt.ItemDataRole.UserRole, r)
            it.setToolTip(r.title)
            it.setSizeHint(QSize(0, 80))
            self.list.addItem(it)
            self._items[r.video_id] = it
        if results:
            self.list.setCurrentRow(0)
        self.show()
        self.raise_()

    def set_thumb(self, vid: str, data: bytes) -> None:
        it = self._items.get(vid)
        if it is None:
            return
        from PySide6.QtGui import QPixmap
        pm = QPixmap()
        if pm.loadFromData(data):
            it.setIcon(QIcon(pm.scaled(256, 144, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                       Qt.TransformationMode.SmoothTransformation)))

    def _activate(self, it) -> None:
        r = it.data(Qt.ItemDataRole.UserRole)
        if r is not None:
            self.close_panel()
            self.play_requested.emit(r.url, r.title)

    def _menu(self, pos) -> None:
        it = self.list.itemAt(pos)
        if it is None:
            return
        r = it.data(Qt.ItemDataRole.UserRole)
        from PySide6.QtWidgets import QMenu
        m = QMenu(self)
        a_play = m.addAction("재생")
        a_dl = m.addAction("미리 받기 (파일로 저장)…")
        a_pl = m.addAction("재생목록에 추가")
        a_q = m.addAction("받을 목록에 담기 (자동 받기)")
        a_qall = m.addAction(f"검색 결과 {self.list.count()}개 모두 받을 목록에 담기")
        a_copy = m.addAction("링크 복사")
        a = m.exec(self.list.viewport().mapToGlobal(pos))
        if a is a_play:
            self._activate(it)
        elif a is a_q:
            self.queue_requested.emit([(r.url, r.title)])
        elif a is a_qall:
            rs = [self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())]
            self.queue_requested.emit([(x.url, x.title) for x in rs if x is not None and not x.is_live])
        elif a is a_pl:
            self.playlist_add_requested.emit(r.url, r.title)
        elif a is a_dl:
            self.close_panel()
            self.download_requested.emit(r.url)
        elif a is a_copy:
            QApplication.clipboard().setText(r.url)

    def close_panel(self) -> None:
        if self.isVisible():
            self.hide()
            self.closed.emit()

    def eventFilter(self, obj, e) -> bool:  # noqa: N802
        if obj is self.list and e.type() == QEvent.Type.KeyPress and e.key() == Qt.Key.Key_Escape:
            self.close_panel()
            return True
        return super().eventFilter(obj, e)


class Compass(QWidget):
    """360도 모드에서 오른쪽 위에 뜨는 시점 나침반. 호박색 부채꼴이 지금 보는 방향과 시야각."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(76, 76)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.yaw = 0.0
        self.fov = math.radians(90)
        self.hide()

    def set_view(self, yaw: float, fov: float) -> None:
        self.yaw, self.fov = yaw, fov
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(1, 1, self.width() - 2, self.height() - 2)
        p.setPen(QPen(QColor(255, 255, 255, 40), 1))
        p.setBrush(QColor(16, 17, 20, 200))
        p.drawEllipse(r)
        inner = r.adjusted(12, 12, -12, -12)
        p.setPen(QPen(QColor(255, 255, 255, 70), 1, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(inner)
        # Qt 각도: 3시 방향이 0, 반시계 + (1/16도 단위). 정면(yaw=0)은 12시.
        span = math.degrees(self.fov)
        center = 90 - math.degrees(self.yaw)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(245, 158, 11, 210))
        wedge = r.adjusted(18, 18, -18, -18)
        p.drawPie(wedge, int((center - span / 2) * 16), int(span * 16))
        p.setBrush(QColor("#fbbf24"))
        c = r.center()
        p.drawEllipse(c, 3, 3)
        p.setPen(QColor(255, 255, 255, 150))
        f = p.font()
        f.setPixelSize(9)
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(c.x() - 10, r.top() + 1, 20, 12), Qt.AlignmentFlag.AlignCenter, "앞")
        p.end()


class TimeField(QLineEdit):
    """시:분:초 입력칸 (00:00:00 틀)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setInputMask("99:99:99")
        self.setMinimumWidth(110)
        self.setMaximumWidth(130)

    def seconds(self) -> float:
        parts = [int(p) if p.strip().isdigit() else 0 for p in self.text().split(":")]
        while len(parts) < 3:
            parts.append(0)
        h, m, sec = parts[:3]
        return float(h * 3600 + m * 60 + sec)

    def set_seconds(self, sec: float) -> None:
        s = int(round(max(0.0, sec)))
        h, rem = divmod(s, 3600)
        m, ss = divmod(rem, 60)
        self.setText(f"{min(h, 99):02d}:{m:02d}:{ss:02d}")


class RecordDialog(QDialog):
    """녹화·녹음 창. 열어 둔 채로 영상을 움직이며 '지금 위치'로 시작·끝을 정할 수 있다."""

    marks_changed = Signal(object, object)       # 시작, 끝 (초) 또는 None
    start_requested = Signal(dict)

    def __init__(self, parent, *, title: str, duration: float, position: float, is_link: bool,
                 is_local_video: bool, out_dir: str) -> None:
        super().__init__(parent)
        self.setWindowTitle("녹화 · 녹음")
        self.setModal(False)
        # 탐색바를 눌러도 메인 창 뒤로 숨지 않게 '도구 창'으로 띄운다
        self.setWindowFlag(Qt.WindowType.Tool, True)
        self.setMinimumWidth(500)
        self.duration = duration
        self._pos_fn = None

        head = QLabel(f"<b style='font-size:15px'>지금 보는 영상을 파일로 저장합니다</b><br>"
                      f"<span style='color:#8b8e99'>{title}</span>")
        head.setWordWrap(True)

        self.r_video = QRadioButton("영상 녹화")
        self.r_audio = QRadioButton("소리만 녹음 (MP3)")
        self.r_video.setChecked(True)
        g1 = QButtonGroup(self)
        g1.addButton(self.r_video)
        g1.addButton(self.r_audio)
        kind = QHBoxLayout()
        kind.addWidget(self.r_video)
        kind.addWidget(self.r_audio)
        kind.addStretch(1)

        self.r_all = QRadioButton("전체")
        self.r_part = QRadioButton("구간 정하기")
        self.r_part.setChecked(True)
        g2 = QButtonGroup(self)
        g2.addButton(self.r_all)
        g2.addButton(self.r_part)
        rng = QHBoxLayout()
        rng.addWidget(self.r_all)
        rng.addWidget(self.r_part)
        rng.addStretch(1)

        self.t_start = TimeField()
        self.t_end = TimeField()
        end0 = min(duration, position + 30) if duration > 0 else position + 30
        self.t_start.set_seconds(position)
        self.t_end.set_seconds(end0)
        for te in (self.t_start, self.t_end):
            te.textChanged.connect(self._changed)
        b_s = QPushButton("지금 위치")
        b_e = QPushButton("지금 위치")
        b_s.setToolTip("재생 중인 위치를 시작으로 (단축키 I)")
        b_e.setToolTip("재생 중인 위치를 끝으로 (단축키 O)")
        b_s.clicked.connect(lambda: self.set_start_now())
        b_e.clicked.connect(lambda: self.set_end_now())
        times = QFormLayout()
        row_s = QHBoxLayout()
        row_s.addWidget(self.t_start)
        row_s.addWidget(b_s)
        row_s.addStretch(1)
        row_e = QHBoxLayout()
        row_e.addWidget(self.t_end)
        row_e.addWidget(b_e)
        row_e.addStretch(1)
        times.addRow("시작", row_s)
        times.addRow("끝", row_e)
        self.lbl_len = QLabel("")
        self.lbl_len.setObjectName("muted")
        times.addRow("", self.lbl_len)
        # 탐색바에서 바로 구간 정하는 방법 안내 (Shift+드래그)
        shift_key = "⇧ Shift" if sys.platform == "darwin" else "Shift"
        hint = QLabel(f"<b style='color:#fbbf24'>탐색바에서 바로 정하기</b><br>"
                      f"<b>{shift_key}</b> 키를 누른 채 아래 재생 막대를 끌면 그 부분이 빨간 띠로 구간이 됩니다. "
                      "빨간 띠의 양 끝을 끌어 늘이고 줄일 수 있고, 띠를 오른쪽 클릭하면 메뉴가 나옵니다. "
                      "재생하면서 <b>I</b>(시작) · <b>O</b>(끝) 키를 눌러도 됩니다.")
        hint.setWordWrap(True)
        hint.setStyleSheet("QLabel { background: rgba(245,158,11,0.10); border: 1px solid rgba(245,158,11,0.35);"
                           " border-radius: 8px; padding: 8px 10px; }")
        times.addRow(hint)
        self.part_box = QWidget()
        self.part_box.setLayout(times)

        self.accurate = QCheckBox("정확한 시각에 맞춰 자르기 (다시 인코딩, 시간이 더 걸림)")
        self.accurate.setToolTip("끄면 몇 초 만에 저장되지만 시작이 앞쪽 장면 전환 지점에 맞춰 1~2초 이를 수 있습니다")
        self.accurate.setVisible(is_local_video)
        note = QLabel(("유튜브·드라이브 영상은 해당 부분만 다시 받아서 저장합니다 (인터넷 필요)."
                       if is_link else "원본 파일에서 잘라 저장합니다. 인터넷이 필요 없습니다.")
                      + f"<br>저장 위치: <b>{out_dir}</b> · 라이브러리 <b>녹화·녹음</b> 목록에 나타납니다.")
        note.setWordWrap(True)
        note.setObjectName("muted")

        self.btn_go = QPushButton("녹화 시작")
        self.btn_go.setObjectName("primary")
        self.btn_go.clicked.connect(self._go)
        b_close = QPushButton("닫기")
        b_close.clicked.connect(self.close)
        btns = QHBoxLayout()
        btns.addStretch(1)
        btns.addWidget(b_close)
        btns.addWidget(self.btn_go)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(head)
        lay.addSpacing(4)
        lay.addLayout(kind)
        lay.addLayout(rng)
        lay.addWidget(self.part_box)
        lay.addWidget(self.accurate)
        lay.addWidget(note)
        lay.addLayout(btns)

        for rb in (self.r_all, self.r_part, self.r_video, self.r_audio):
            rb.toggled.connect(self._changed)
        if duration <= 0:
            self.r_all.setEnabled(False)
        self._changed()

    def set_position_source(self, fn) -> None:
        self._pos_fn = fn

    def set_range(self, a: float | None, b: float | None) -> None:
        """탐색바에서 정한 구간을 시간 칸에 반영."""
        self.r_part.setChecked(True)
        if a is not None:
            self.t_start.set_seconds(a)
        if b is not None:
            self.t_end.set_seconds(b)

    def set_start_now(self) -> None:
        if self._pos_fn:
            self.r_part.setChecked(True)
            self.t_start.set_seconds(self._pos_fn())
            if self.t_end.seconds() <= self.t_start.seconds():
                end = self._pos_fn() + 30
                self.t_end.set_seconds(min(end, self.duration) if self.duration > 0 else end)

    def set_end_now(self) -> None:
        if self._pos_fn:
            self.r_part.setChecked(True)
            self.t_end.set_seconds(self._pos_fn())

    def range(self) -> tuple[float | None, float | None]:
        if self.r_all.isChecked():
            return None, None
        a, b = self.t_start.seconds(), self.t_end.seconds()
        if self.duration > 0:
            b = min(b, self.duration)
        return a, b

    def _changed(self, *_a) -> None:
        if not hasattr(self, "btn_go"):      # 만드는 도중 시간칸 신호가 먼저 올 때
            return
        part = self.r_part.isChecked()
        self.part_box.setEnabled(part)
        a, b = self.range()
        audio = self.r_audio.isChecked()
        self.accurate.setEnabled(not audio)
        self.btn_go.setText("녹음 시작" if audio else "녹화 시작")
        if part:
            ok = b is not None and a is not None and b - a >= 0.5
            self.lbl_len.setText(f"길이 {fmt_time(b - a)}" if ok else "끝이 시작보다 뒤여야 합니다")
            self.btn_go.setEnabled(ok)
        else:
            self.btn_go.setEnabled(True)
        self.marks_changed.emit(a, b)

    def _go(self) -> None:
        a, b = self.range()
        self.start_requested.emit({"start": a, "end": b, "audio": self.r_audio.isChecked(),
                                   "accurate": self.accurate.isChecked() and self.accurate.isVisible()})

    def closeEvent(self, e) -> None:
        self.marks_changed.emit(None, None)
        super().closeEvent(e)


# ====================================================================== 메인 창
class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.settings = Settings()
        self.ytdlp = bootstrap.find_tool("yt-dlp")
        self.ffmpeg = bootstrap.find_tool("ffmpeg")
        self.ffprobe = bootstrap.find_tool("ffprobe")
        self.js_runtime = next((r for r in ("deno", "node", "bun") if bootstrap.find_tool(r)), None)
        if self.ffmpeg:   # yt-dlp 구간 받기는 PATH 의 ffmpeg 만 본다
            bootstrap.add_to_path(str(Path(self.ffmpeg).parent))
        # 어린이용 영상 403 대응: PO 토큰 실행 파일이 있으면 yt-dlp 플러그인을 켠다 (yt-dlp 를 쓰기 전에)
        self.pot_cli = bootstrap.enable_po_token_plugin()

        self.setWindowTitle(APP_NAME)
        self.resize(1280, 820)
        self.setAcceptDrops(True)
        self._current: str = ""
        self._current_is_youtube = False
        self._fullscreen = False
        self._dock_state: dict = {}   # 전체화면 들어갈 때 도크별 보임 여부 (QDockWidget → bool)
        self._probe = _ProbeNotifier()
        self._cloud_probe = ""          # 드라이브 파일: 첫 화면 뒤에 검사할 경로
        self._cloud_timer = QTimer(self)  # '끝까지 받아 두기' 진행 표시
        self._cloud_timer.setInterval(1000)
        self._cloud_timer.timeout.connect(self._cloud_progress)
        self._cloud_job: dict | None = None   # 통째로 받는 중인 파일 (맥 빠른 길)
        self._cloud_sig = _CloudNotifier()
        self._cloud_sig.fetched.connect(self._on_cloud_fetched)
        self._probe.result.connect(self._on_probe_result)
        self._stitch_sig = _StitchNotifier()
        self._stitch_sig.camera.connect(self._on_stitch_camera)
        self._stitch_sig.aligned.connect(self._on_stitch_aligned)
        self._stitch_sig.failed.connect(self._on_stitch_failed)
        self._stitch_cam = None
        self._stitch_dialog: StitchDialog | None = None
        self._stitch_busy = False

        # --- 플레이어
        self.player = MpvWidget(
            ytdl_path=self.ytdlp, js_runtime=self.js_runtime,
            stream_max_height=self.settings.stream_max_height,
            vr_hq=self.settings.vr_hq, vr_max_magnification=self.settings.vr_max_magnification,
            hwdec_mode=self.settings.hwdec_mode, display_sync=self.settings.display_sync,
            sync_bad_renderer=str(self.settings.q.value("play/display_sync_bad", "") or ""),
        )
        self.player.set_volume(self.settings.volume)
        if self.settings.audio_device and self.settings.audio_device != "auto":
            try:
                self.player.mpv["audio-device"] = self.settings.audio_device
            except Exception:  # noqa: BLE001
                pass
        self.controls = ControlBar()
        self.controls.set_volume(self.settings.volume)

        # --- 링크 입력줄
        logo = QLabel()
        logo.setObjectName("logo")
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setPixmap(icons.pixmap("play", "#1b1206", 14))
        brand = QLabel("ClassPlayer")
        brand.setObjectName("brand")
        self.url_edit = QLineEdit()
        self.url_edit.setObjectName("url")
        self.url_edit.setPlaceholderText("유튜브 링크를 붙여넣거나, 노래·영상 제목을 쓰고 Enter (유튜브 검색)")
        self.url_edit.setToolTip("유튜브 링크를 붙여 넣으면 바로 재생 · 제목을 쓰고 Enter 면 유튜브 검색 · 파일 경로도 됩니다 (⌘L)")
        self.url_edit.setClearButtonEnabled(True)
        self.url_edit.addAction(QIcon(icons.pixmap("link", "#8b8e99", 16)), QLineEdit.ActionPosition.LeadingPosition)
        self.url_edit.returnPressed.connect(self.play_from_url_bar)
        self.url_edit.textEdited.connect(self._on_url_typed)

        def topbtn(text: str, name: str, color: str = "#e7e8ec") -> QPushButton:
            b = QPushButton(text)
            b.setIcon(QIcon(icons.pixmap(name, color, 16)))
            b.setIconSize(QSize(16, 16))
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            return b

        btn_paste = topbtn("붙여넣고 재생", "play", "#1b1206")
        btn_paste.setObjectName("primary")
        btn_paste.setToolTip("복사한 링크를 바로 재생 (⌘V). 입력칸에 쓴 링크가 있으면 그것을 재생")
        btn_paste.clicked.connect(self.play_from_clipboard)
        btn_dl = topbtn("미리 받기", "download")
        btn_dl.setToolTip("수업 전에 유튜브 영상을 파일로 받아 두기 (⌘D)")
        btn_dl.clicked.connect(self.open_download_dialog)
        btn_open = topbtn("파일", "folder")
        btn_open.setToolTip("컴퓨터에 있는 영상·음악 파일 열기 (⌘O)")
        btn_open.clicked.connect(self.open_file_dialog)
        btn_explorer = topbtn("폴더", "explorer")
        btn_explorer.setToolTip("통영상 탐색기: 지금 영상이 있는 폴더를 썸네일로 보기 · 마우스를 올리면 장면 미리보기 · "
                                "Space 크게 보기 (⌘E)")
        btn_explorer.clicked.connect(self.open_explorer)
        self._explorer: ipc.ExplorerLauncher | None = None
        urlrow = QHBoxLayout()
        urlrow.setContentsMargins(12, 6, 12, 6)   # 영상 자리를 넓히려고 위아래를 얇게
        urlrow.setSpacing(10)
        urlrow.addWidget(logo)
        urlrow.addWidget(brand)
        urlrow.addSpacing(6)
        urlrow.addWidget(self.url_edit, 1)
        urlrow.addWidget(btn_paste)
        urlrow.addWidget(btn_dl)
        urlrow.addWidget(btn_open)
        urlrow.addWidget(btn_explorer)
        self.url_bar = QWidget()
        self.url_bar.setObjectName("urlbar")
        self.url_bar.setLayout(urlrow)

        central = QWidget()
        central.setObjectName("central")
        v = QVBoxLayout(central)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(self.url_bar)
        self.banner = ClipboardBanner()
        self.banner.play_clicked.connect(self._banner_play)
        self.banner.download_clicked.connect(self._banner_download)
        v.addWidget(self.banner)
        self.stage = QWidget()            # 영상 + (전체화면 때) 떠 있는 컨트롤바
        self.stage.setStyleSheet("background: #000;")
        sv = QVBoxLayout(self.stage)
        sv.setContentsMargins(0, 0, 0, 0)
        # 영상 자리: 0 = 영상(mpv), 1 = 음악 재생 화면. 영상 위에 겹치지 않고 바꿔 끼운다(맥 흐림 문제).
        self.music = MusicView()
        self.music.set_level_source(self._audio_level_db)
        self.stage_stack = QStackedWidget()
        self.stage_stack.addWidget(self.player)
        self.stage_stack.addWidget(self.music)
        sv.addWidget(self.stage_stack)
        self._media_audio = False        # 지금 연 것이 음악(소리) 파일인지
        self._music_on = False
        self._cover_for = ""
        self._cover_sig = _CoverNotifier()
        self._cover_sig.ready.connect(self._on_cover)
        self.stage.installEventFilter(self)
        self.toast = Toast(self.stage)
        self.loading = QLabel("", self.stage)
        self.loading.setObjectName("loading")
        self.loading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.loading.hide()
        self.hud = QWidget(self.stage)
        self.hud.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        hl = QHBoxLayout(self.hud)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(6)
        self.hud_vr = QLabel("")
        self.hud_vr.setObjectName("hudamber")
        self.hud_codec = QLabel("")
        self.hud_codec.setObjectName("hud")
        self.hud_speed = QLabel("")
        self.hud_speed.setObjectName("hudamber")
        self.hud_subs = QLabel("자막 켜짐")
        self.hud_subs.setObjectName("hud")
        self.hud_rec = QLabel("")
        self.hud_rec.setObjectName("hudrec")
        self.hud_pl = QLabel("")
        self.hud_pl.setObjectName("hud")
        for w in (self.hud_rec, self.hud_pl, self.hud_vr, self.hud_subs, self.hud_codec, self.hud_speed):
            hl.addWidget(w)
            w.hide()
        self.hud.move(16, 14)
        self.hud.hide()
        self._hud_timer = QTimer(self)
        self._hud_timer.setSingleShot(True)
        self._hud_timer.setInterval(4000)
        self._hud_timer.timeout.connect(self._hide_hud_info)
        self.compass = Compass(self.stage)
        self._audio_only = False
        v.addWidget(self.stage, 1)
        v.addWidget(self.controls)
        self._central_layout = v
        self.setCentralWidget(central)

        # --- 도크: 라이브러리, 다운로드
        self.library = LibraryPanel(self.settings.library_folders, [self.settings.download_dir],
                                    ffmpeg=self.ffmpeg, ffprobe=self.ffprobe)
        self.library.play_requested.connect(self._play_from_library)
        self.library.open_saved_requested.connect(self.open_save_folder)
        self.library.change_saved_requested.connect(self._change_download_dir)
        self.library.folders_changed.connect(lambda f: setattr(self.settings, "library_folders", f))
        self.dock_library = QDockWidget("라이브러리", self)
        self.dock_library.setObjectName("dock_library")
        self.dock_library.setWidget(self.library)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.dock_library)

        # --- 재생목록 (라이브러리 옆 탭)
        self.playlists = PlaylistStore(parent=self)
        self.playlist_panel = PlaylistPanel(self.playlists)
        self.playlist_panel.play_requested.connect(self.play_playlist)
        self.playlist_panel.add_current_requested.connect(self._add_current_to_playlist)
        self.playlists.position_changed.connect(lambda _n, _i: self._refresh_playlist_hud())
        self.playlists.position_changed.connect(lambda _n, _i: QTimer.singleShot(0, self._update_source_ui))
        self.dock_playlist = QDockWidget("재생목록", self)
        self.dock_playlist.setObjectName("dock_playlist")
        self.dock_playlist.setWidget(self.playlist_panel)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.dock_playlist)
        self.tabifyDockWidget(self.dock_library, self.dock_playlist)
        self.dock_library.raise_()
        self._from_playlist = False
        self._from_library = False
        self._source = ""            # 지금 재생의 출처: "playlist" | "library" | "" (링크·파일 하나)
        self.library.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.library.list.customContextMenuRequested.connect(self._library_menu)

        # --- 자동 받기 (라이브러리·재생목록 옆 탭)
        self.autodl_store = AutoDownloadStore(parent=self)
        self.autodl_panel = AutoDownloadPanel(self.autodl_store)
        self.autodl_panel.pause_streaming.setChecked(self.settings.auto_pause_streaming)
        self.dock_autodl = QDockWidget("자동 받기", self)
        self.dock_autodl.setObjectName("dock_autodl")
        self.dock_autodl.setWidget(self.autodl_panel)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.dock_autodl)
        self.tabifyDockWidget(self.dock_playlist, self.dock_autodl)
        self.dock_library.raise_()

        self.downloads = DownloadPanel()
        self.downloads.play_requested.connect(self.open_target)
        self.downloads.job_finished.connect(lambda _p: self.library.rescan())
        self.dock_downloads = QDockWidget("다운로드", self)
        self.dock_downloads.setObjectName("dock_downloads")
        self.dock_downloads.setWidget(self.downloads)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock_downloads)
        self.dock_downloads.hide()
        self._build_side_rail()

        # 자동 받기 실행기: 받을 목록을 앞에서부터 하나씩 (기존 미리 받기 작업으로, 다운로드 창에 진행 표시)
        self.autodl = AutoDownloader(self.autodl_store, self._make_auto_job, self._auto_wait_reason,
                                     js_runtime=self.js_runtime, parent=self)
        self.autodl.status_changed.connect(self.autodl_panel.set_status)
        self.autodl.item_finished.connect(self._on_auto_item_finished)
        self.autodl.source_fetched.connect(self._on_source_fetched)
        self._first_sources: set[int] = set()
        ap = self.autodl_panel
        ap.enabled_toggled.connect(self._set_autodl_enabled)
        ap.pause_streaming_toggled.connect(lambda on: setattr(self.settings, "auto_pause_streaming", on))
        ap.add_playlist_link_requested.connect(self._add_playlist_source)
        ap.add_liked_requested.connect(self._add_liked_source)
        ap.add_link_requested.connect(self._queue_link_dialog)
        ap.check_now_requested.connect(lambda: self.autodl.check_sources(force=True))
        ap.play_requested.connect(self.open_target)
        ap.reveal_requested.connect(reveal_in_folder)
        self.playlist_panel.download_links_requested.connect(self._queue_playlist_links)
        QTimer.singleShot(4000, self.autodl.start)

        # --- 상태 표시줄
        self.lbl_title = QLabel("")
        self.lbl_info = QLabel("")
        self.lbl_info.setObjectName("muted")
        self.lbl_vr = QLabel("")
        self.statusBar().addWidget(self.lbl_title, 1)
        self.statusBar().addPermanentWidget(self.lbl_vr)
        self.statusBar().addPermanentWidget(self.lbl_info)
        self._hwdec = ""
        self._codec = ""

        # --- SponsorBlock
        self.skipper = SponsorSkipper(self.settings.sponsorblock_categories)
        self.skipper.request_seek.connect(lambda t: self.player.seek_absolute(t, exact=True))
        self.skipper.skipped.connect(lambda label, secs: self.statusBar().showMessage(f"{label} 구간 {secs:.0f}초 건너뜀", 4000))
        self.skipper.segments_loaded.connect(
            lambda vid, n: self.statusBar().showMessage(f"SponsorBlock: 건너뛸 구간 {n}개", 3000) if n else None)

        # --- 유튜브 주소 풀기
        self.resolver = StreamResolver(self.js_runtime, self.settings.stream_max_height,
                                       js_runtime_path=bootstrap.find_tool(self.js_runtime) if self.js_runtime else None,
                                       pot_cli=self.pot_cli)
        self.resolver.warm_up()
        self.resolver.resolved.connect(self._on_stream_resolved)
        self.resolver.retrying.connect(
            lambda u, n, t: u == self._current and self._show_loading(
                f"유튜브가 주소를 거절해 다른 방법으로 받는 중… ({n}/{t})"))
        self.resolver.failed.connect(self._on_stream_failed)

        # --- 전체화면 컨트롤 자동 숨김
        self._hide_timer = QTimer(self)
        self._hide_timer.setInterval(2500)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._auto_hide_controls)

        # --- 탐색 미리보기
        self.thumbs = ThumbnailProvider(self.ffmpeg)
        self.player.pause_changed.connect(lambda paused: self.thumbs.set_playing(not paused))
        self.preview = SeekPreview()
        self._preview_t = 0.0
        self.thumbs.ready.connect(self._refresh_preview)
        self.controls.preview_hover.connect(self._on_preview_hover)
        self.controls.preview_leave.connect(self.preview.hide)
        self.controls.seek_preview.connect(lambda t: self._on_preview_hover(t, None))

        # --- 클립보드 유튜브 링크 감지
        self._last_clip = ""
        QApplication.instance().applicationStateChanged.connect(self._on_app_state)
        QApplication.clipboard().dataChanged.connect(self._check_clipboard)

        # --- 유튜브 검색
        self.searcher = YouTubeSearcher(self)
        self.search_panel = SearchPanel(self)
        self.searcher.results.connect(self._on_search_results)
        self.searcher.failed.connect(lambda q, m: self.search_panel.show_error(q, m))
        self.searcher.thumb.connect(self.search_panel.set_thumb)
        self.search_panel.play_requested.connect(self._play_search_result)
        self.search_panel.download_requested.connect(self._download_search_result)
        self.search_panel.playlist_add_requested.connect(lambda u, t: self._add_to_playlist_menu(u, t))
        self.search_panel.queue_requested.connect(lambda entries: self._queue_add(entries, "검색"))
        self.search_panel.closed.connect(lambda: self.url_edit.setFocus())
        self.url_edit.installEventFilter(self)

        # --- 녹화 · 업데이트
        self._rec_dialog: RecordDialog | None = None
        self.updater = Updater(self)
        self.updater.checked.connect(self._on_update_checked)
        self.updater.progress.connect(self._on_update_progress)
        self.updater.prepared.connect(self._on_update_prepared)
        self.updater.failed.connect(self._on_update_failed)
        self._update_silent = True
        self._update_dialog: QProgressDialog | None = None
        self._release = None
        QTimer.singleShot(8000, self._auto_check_update)

        self._connect_player()
        self._build_menus()
        QApplication.instance().installEventFilter(self)
        self.player.setFocus()

    # ------------------------------------------------------------------ 연결
    def _connect_player(self) -> None:
        p, c = self.player, self.controls
        p.position_changed.connect(c.set_position)
        c.prev_clicked.connect(self.play_prev)
        c.source_clicked.connect(self._reveal_source)
        c.next_clicked.connect(self.play_next)
        p.position_changed.connect(self.skipper.on_position)
        p.duration_changed.connect(c.set_duration)
        p.pause_changed.connect(c.set_paused)
        p.pause_changed.connect(lambda paused: self.music.set_playing(not paused))
        p.volume_changed.connect(lambda v: c.set_volume(int(v)))
        p.mute_changed.connect(c.set_muted)
        p.media_title_changed.connect(self._on_title)
        # 가장자리 조작판 (다른 프로그램을 쓰면서 화면 가장자리에서 조작)
        self.edge = EdgePanel(self, edge=str(self.settings.q.value("mini/edge", "top")))
        self.edge.enabled = self.settings.q.value("mini/enabled", True, type=bool)
        p.pause_changed.connect(self.edge.set_paused)
        p.position_changed.connect(self.edge.set_position)
        p.duration_changed.connect(self.edge.set_duration)
        p.volume_changed.connect(lambda v: self.edge.set_volume(int(v)))
        p.mute_changed.connect(self.edge.set_muted)
        self.edge.set_nav("")
        self.edge.set_paused(True)
        self.edge.set_volume(int(self.settings.volume))
        QTimer.singleShot(1000, self.edge.start)
        p.file_loaded.connect(self._on_file_loaded)
        p.hwdec_changed.connect(self._on_hwdec)
        p.hwdec_error.connect(self._on_hwdec_error)
        p.screenshot_done.connect(self._on_screenshot_done)
        p.codec_changed.connect(self._on_codec)
        p.video_size_changed.connect(lambda _w, _h: self._update_info())
        p.video_size_changed.connect(self._on_video_size_for_fit)
        p.log_message.connect(self._on_log)
        p.clicked.connect(self.player.toggle_pause)
        p.double_clicked.connect(self.toggle_fullscreen)
        p.mouse_moved.connect(self._on_mouse_moved)
        p.wheel_scrolled.connect(lambda d: self._nudge_volume(5 * d))
        p.vr_changed.connect(self._on_vr_changed)
        p.buffering_changed.connect(self._on_buffering)
        p.load_failed.connect(self._on_load_failed)
        p.audio_failed.connect(self._on_audio_failed)
        p.eof_reached.connect(self._on_eof)
        p.subs_changed.connect(self._on_subs_changed)
        self.resolver.started.connect(self._on_resolve_started)

        c.play_clicked.connect(p.toggle_pause)
        c.relative_seek.connect(p.seek_relative)
        c.seek_requested.connect(lambda t: p.seek_absolute(t, exact=True))
        c.volume_changed.connect(self._set_volume)
        c.mute_clicked.connect(p.toggle_mute)
        c.speed_changed.connect(p.set_speed)
        c.subs_clicked.connect(self.cycle_subtitles)
        c.vr_toggled.connect(self.set_vr)
        c.vr_reset_clicked.connect(p.vr_reset)
        c.fullscreen_clicked.connect(self.toggle_fullscreen)
        c.screenshot_clicked.connect(self.take_screenshot)
        c.record_clicked.connect(self.open_record_dialog)
        c.range_edited.connect(self._on_range_edited)
        c.range_context.connect(self._on_range_context)
        # 헤드셋 버튼: 메뉴 체크만 바꾸면 안 된다(메뉴 동작은 triggered 에만 이어져 있음) → 직접 켜고 끈다
        c.audio_only_toggled.connect(self._on_audio_button)
        c.speed_changed.connect(self._show_speed_hud)

    def _build_menus(self) -> None:
        mb = self.menuBar()

        def act(menu, text, slot, shortcut=None, checkable=False, checked=False):
            a = QAction(text, self)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            a.setCheckable(checkable)
            a.setChecked(checked)
            a.triggered.connect(slot)
            menu.addAction(a)
            return a

        m_file = mb.addMenu("파일")
        act(m_file, "파일 열기…", self.open_file_dialog, "Ctrl+O")
        act(m_file, "통영상 탐색기 (폴더를 썸네일로)…", self.open_explorer, "Ctrl+E")
        act(m_file, "링크 입력창으로", lambda: (self.url_edit.setFocus(), self.url_edit.selectAll()), "Ctrl+L")
        act(m_file, "유튜브 다운로드…", self.open_download_dialog, "Ctrl+D")
        act(m_file, "복사한 링크 붙여넣고 재생", self.play_from_clipboard, "Ctrl+V")
        self.m_recent = m_file.addMenu("최근 항목")
        self.m_recent.aboutToShow.connect(self._fill_recent)
        m_file.addSeparator()
        act(m_file, "저장 폴더 열기 (녹화·녹음·미리 받기)", self.open_save_folder, "Ctrl+Shift+O")
        act(m_file, "유튜브에서 열기 (브라우저)", self._open_in_browser)
        act(m_file, "캡처 폴더 열기", lambda: self._open_folder(Path(self.settings.capture_dir)))
        act(m_file, "라이브러리 폴더 추가…", self.library.add_folder_dialog)
        act(m_file, "종료", self.close, "Ctrl+Q")

        m_play = mb.addMenu("재생")
        act(m_play, "재생/일시정지", self.player.toggle_pause)
        act(m_play, "정지", self.player.stop)
        act(m_play, "10초 뒤로", lambda: self.player.seek_relative(-10))
        act(m_play, "10초 앞으로", lambda: self.player.seek_relative(10))
        act(m_play, "자막 전환", self.player.cycle_subtitles)
        act(m_play, "오디오 트랙 전환", self.player.cycle_audio)
        self.a_shot = act(m_play, "화면 캡처", self.take_screenshot)
        self.a_sponsor = act(m_play, "협찬 구간 자동 건너뛰기 (SponsorBlock)", self._toggle_sponsor, checkable=True, checked=True)
        self.a_audio_only = act(m_play, "소리만 재생 (영상 끄기)", self.toggle_audio_only, "Ctrl+B", checkable=True)
        m_play.addSeparator()
        act(m_play, "다음 영상 (재생목록·라이브러리, N)", self.play_next)
        act(m_play, "이전 영상 (재생목록·라이브러리, P)", self.play_prev)
        act(m_play, "재생목록 보기", self.show_playlist, "Ctrl+Shift+L")
        # 반복: 안 함 / 한 곡 반복 / 목록 반복 (재생 막대 반복 버튼·재생목록 '목록 반복'과 같은 상태)
        m_rep = m_play.addMenu("반복")
        g_rep = QActionGroup(self)
        self.a_repeat = {}
        for mode, text in (("off", "반복 안 함"), ("one", "한 곡 반복"), ("list", "목록 반복 (재생목록)")):
            a = QAction(text, self)
            a.setCheckable(True)
            a.triggered.connect(lambda _c=False, m=mode: self.set_repeat_mode(m))
            g_rep.addAction(a)
            m_rep.addAction(a)
            self.a_repeat[mode] = a
        m_rep.addSeparator()
        act(m_rep, "반복 바꾸기", self.cycle_repeat, "Ctrl+T")
        act(m_file, "받을 목록에 담기 (입력칸의 유튜브 링크, 자동 받기)", self._queue_from_url_bar, "Ctrl+Shift+D")
        act(m_file, "자동 받기 보기", lambda: self._show_dock(self.dock_autodl))
        act(m_play, "지금 영상을 재생목록에 추가", lambda: self._add_to_playlist_menu(self._current, self.lbl_title.text() if is_url(self._current) else "") if self._current else self.notify("먼저 영상을 열어 주세요"))
        m_play.addSeparator()
        act(m_play, "녹화 · 녹음…", self.open_record_dialog, "Ctrl+R")
        act(m_play, "녹화 구간 시작 = 지금 위치 (I)", lambda: self._mark_now(True))
        act(m_play, "녹화 구간 끝 = 지금 위치 (O)", lambda: self._mark_now(False))
        act(m_play, "녹화·녹음 목록 보기", self.show_recordings)

        # 반복 상태 되살리기 (한 곡 반복은 설정, 목록 반복은 재생목록 저장 파일에 있음)
        self._repeat_mode = "off"
        self.playlist_panel.repeat.toggled.connect(self._on_list_repeat_box)
        one = self.settings.q.value("play/repeat_one", False, type=bool)
        self.set_repeat_mode("one" if one else ("list" if self.playlists.repeat else "off"), announce=False)
        self.controls.repeat_clicked.connect(self.cycle_repeat)
        # 마우스를 올리면 나오는 안내: 옆 창 탭 설명 + 윈도우에서는 단축키를 Ctrl+ 로
        self.tabifiedDockWidgetActivated.connect(lambda _d: QTimer.singleShot(0, self._apply_tab_tips))
        QTimer.singleShot(800, self._apply_tab_tips)
        QTimer.singleShot(0, self._localize_tooltips)

        m_view = mb.addMenu("보기")
        self.a_edge = act(m_view, "가장자리 조작판 (다른 프로그램을 쓰면서 조작)", lambda on: self.set_edge_panel(enabled=on),
                          checkable=True, checked=self.edge.enabled)
        m_edge = m_view.addMenu("조작판 위치")
        g_edge = QActionGroup(self)
        self.a_edge_pos = {}
        for key, label in EDGES:
            a = QAction(label, self)
            a.setCheckable(True)
            a.setChecked(key == self.edge.edge)
            a.triggered.connect(lambda _c=False, k=key: self.set_edge_panel(edge=k))
            g_edge.addAction(a)
            m_edge.addAction(a)
            self.a_edge_pos[key] = a
        m_view.addSeparator()
        act(m_view, "전체화면", self.toggle_fullscreen, "Ctrl+F")
        self.a_vr = act(m_view, "360도 모드", lambda on: self.set_vr(on), checkable=True)
        act(m_view, "창을 영상 크기에 맞추기 (검은 띠 없애기)", lambda: self.fit_window_to_video(user=True), "Ctrl+0")
        self.a_fit = act(m_view, "영상 열 때 창 크기 자동 맞추기", lambda on: setattr(self.settings, "fit_window", on),
                         checkable=True, checked=self.settings.fit_window)
        act(m_view, "시점 초기화", self.player.vr_reset)
        m_proj = m_view.addMenu("360도 투영 방식")
        g = QActionGroup(self)
        self.a_proj = {}
        for key, label in (("equirect", "등장방형 (일반 360도 파일)"), ("eac", "유튜브 EAC 큐브맵"),
                           ("dfisheye", "듀얼 피쉬아이 (Insta360 원본 insv)")):
            a = act(m_proj, label, lambda _c, k=key: self._set_projection(k), checkable=True, checked=(key == "equirect"))
            g.addAction(a)
            self.a_proj[key] = a
        act(m_view, "360 이음새 맞추기…", self.open_stitch_dialog, "Ctrl+Shift+3")
        m_fe = m_view.addMenu("듀얼 피쉬아이 설정")
        g_fe = QActionGroup(self)
        for fov in (180.0, 190.0, 200.0, 210.0):
            a = act(m_fe, f"렌즈 화각 {fov:g}°", lambda _c, f=fov: self._set_fisheye(fov=f), checkable=True, checked=(fov == 190.0))
            g_fe.addAction(a)
        act(m_fe, "앞/뒤 렌즈 좌우 바꾸기", lambda on: self._set_fisheye(swap=on), checkable=True)
        m_stereo = m_view.addMenu("입체(3D) 배치")
        g2 = QActionGroup(self)
        self.a_stereo = {}
        for key, label in (("mono", "없음 (모노)"), ("tb", "상하 분할"), ("sbs", "좌우 분할")):
            a = act(m_stereo, label, lambda _c, k=key: self._set_stereo(k), checkable=True, checked=(key == "mono"))
            g2.addAction(a)
            self.a_stereo[key] = a
        m_view.addSeparator()
        self.a_hq = act(m_view, "360도 고품질 표본화 (바이큐빅)", self._toggle_hq, checkable=True, checked=self.settings.vr_hq)
        m_mag = m_view.addMenu("360도 확대 한계 (화질 보호)")
        g3 = QActionGroup(self)
        cur = self.settings.vr_max_magnification
        for val, label in ((2.0, "2배까지 (가장 선명)"), (3.0, "3배까지 (기본)"), (4.0, "4배까지"), (100.0, "제한 없음")):
            a = act(m_mag, label, lambda _c, v=val: self._set_max_mag(v), checkable=True, checked=abs(cur - val) < 0.01)
            g3.addAction(a)
        m_view.addSeparator()
        act(m_view, "라이브러리 펼치기·접기", lambda: self.toggle_side("library"), "Ctrl+1")
        act(m_view, "재생목록 펼치기·접기", lambda: self.toggle_side("playlist"))
        act(m_view, "자동 받기 펼치기·접기", lambda: self.toggle_side("autodl"))
        act(m_view, "다운로드 창 보이기·숨기기", self._toggle_downloads, "Ctrl+2")
        act(m_view, "옆 창 접기", lambda: self.collapse_side(), "Ctrl+\\")
        self.a_side_auto = act(m_view, "재생을 시작하면 옆 창 접기", self._set_side_autocollapse, checkable=True,
                               checked=self.settings.q.value("view/side_autocollapse", True, type=bool))
        act(m_view, "라이브러리 검색", self._focus_search, "Ctrl+Shift+F")

        m_set = mb.addMenu("설정")
        m_q = m_set.addMenu("유튜브 스트리밍 최대 화질")
        g4 = QActionGroup(self)
        for h, label in ((720, "720p"), (1080, "1080p (기본)"), (1440, "1440p"), (2160, "4K"), (4320, "8K")):
            a = act(m_q, label, lambda _c, hh=h: self._set_stream_height(hh), checkable=True,
                    checked=(h == self.settings.stream_max_height))
            g4.addAction(a)
        act(m_set, "다운로드 폴더 변경…", self._change_download_dir)
        act(m_set, "캡처 저장 폴더 변경…", self._change_capture_dir)
        self.m_audio = m_set.addMenu("소리 출력 장치")
        self.m_audio.aboutToShow.connect(self._fill_audio_devices)
        # 영상 풀기 방식: 화면이 깨지거나(색이 늦게 따라옴) 소리가 끊길 때 바꿔 본다. 재생 중에도 바로 적용.
        self.m_hwdec = m_set.addMenu("영상 풀기 방식 (화면·소리가 이상할 때)")
        g_hw = QActionGroup(self)
        self.a_hwdec = {}
        win = sys.platform == "win32"
        for mode, text, tip in (
            ("auto", "자동 (권장)", "운영체제에 맞는 가장 안정적인 방식"),
            ("direct", "그래픽 카드 직접 연결 (v0.6.1 까지 방식)", "복사 없이 그래픽 카드 결과를 바로 그림. 빠르지만 일부 그래픽 카드에서 화면이 깨질 수 있음"),
            ("dxva2", "예전 방식 (DXVA2)", "오래된 그래픽 카드에서 '자동'이 이상할 때"),
            ("no", "CPU 로만 풀기 (그래픽 카드 안 씀)", "가장 호환성이 좋지만 4K 같은 큰 영상은 끊길 수 있음"),
        ):
            if not win and mode in ("direct", "dxva2"):
                continue    # 맥은 '자동'이 곧 그래픽 카드 직접 연결
            a = QAction(text, self)
            a.setCheckable(True)
            a.setChecked(mode == self.player.hwdec_mode)
            a.setToolTip(tip)
            a.triggered.connect(lambda _c=False, m=mode: self._set_hwdec_mode(m))
            g_hw.addAction(a)
            self.m_hwdec.addAction(a)
            self.a_hwdec[mode] = a
        self.m_hwdec.setToolTipsVisible(True)
        self.a_display_sync = act(m_set, "화면 박자 맞춤 (부드러운 재생)", self._set_display_sync, checkable=True,
                                  checked=self.player.display_sync)
        self.a_display_sync.setToolTip("모니터 주사율에 맞춰 프레임을 내보내 끊김 없이 보이게 합니다. "
                                       "화면이 오히려 이상하면 끄세요")
        m_set.addSeparator()
        act(m_set, "기본 영상 플레이어로 등록…", self.register_default_player)

        m_help = mb.addMenu("도움말")
        act(m_help, "단축키", lambda: QMessageBox.information(self, "단축키", f"<pre>{bootstrap.keys(HELP_TEXT)}</pre>"))
        act(m_help, "환경 정보", self._show_env)
        m_help.addSeparator()
        act(m_help, "업데이트 확인…", lambda: self.check_update(silent=False))
        act(m_help, "오류 신고…", self.report_bug)
        m_help.addSeparator()
        act(m_help, "이용 안내 (저작권·개인정보)…", lambda: NoticeDialog(self).exec())
        act(m_help, "오픈소스 라이선스…", lambda: LicenseDialog(self).exec())
        m_help.addSeparator()
        act(m_help, "다운로드 사이트 (hwansang.kr/tools)", lambda: QDesktopServices.openUrl(QUrl(DOWNLOAD_SITE)))
        act(m_help, "ClassPlayer 정보 (제작자: 다있쌤 로디)…", lambda: AboutDialog(self).exec())

    # ------------------------------------------------------------------ 열기/재생
    def play_from_url_bar(self) -> None:
        text = self.url_edit.text().strip()
        if not text:
            return
        if self._is_search_text(text):
            self.search_youtube(text)
            return
        self.open_target(text)
        self.player.setFocus()

    # ------------------------------------------------------------------ 유튜브 검색
    @staticmethod
    def _is_search_text(text: str) -> bool:
        t = text.strip()
        return bool(t) and not is_url(t) and not Path(os.path.expanduser(t)).exists()

    def search_youtube(self, query: str) -> None:
        self.search_panel.show_loading(query)
        self._place_search_panel()
        self.searcher.search(query)

    def _on_search_results(self, query: str, results) -> None:
        self.search_panel.show_results(query, results)
        self._place_search_panel()
        self.search_panel.list.setFocus()

    def _place_search_panel(self) -> None:
        sp = self.search_panel
        if not sp.isVisible():
            return
        tl = self.url_edit.mapTo(self, QPoint(0, self.url_edit.height() + 6))
        w = max(560, self.url_edit.width())
        x = min(tl.x(), max(0, self.width() - w - 8))
        h = min(620, max(240, self.height() - tl.y() - 40))
        sp.setGeometry(x, tl.y(), min(w, self.width() - 16), h)
        sp.raise_()

    def _play_search_result(self, url: str, title: str) -> None:
        self.open_target(url)
        self.player.setFocus()

    def _download_search_result(self, url: str) -> None:
        self.url_edit.setText(url)
        self.open_download_dialog()

    def on_file_renamed(self, old: str, new: str) -> None:
        """통영상 탐색기에서 파일 이름을 바꿈: 재생목록·최근 목록·지금 재생 중인 파일 경로를 새 이름으로."""
        n = self.playlists.replace_path(old, new)
        rec = self.settings.recent
        if old in rec:
            self.settings.q.setValue("player/recent", [new if r == old else r for r in rec])
        if self._current and not is_url(self._current) and \
                os.path.normcase(os.path.abspath(self._current)) == os.path.normcase(os.path.abspath(old)):
            self._current = new                          # 재생은 그대로 이어진다 (열린 파일)
            self.url_edit.setText(new)
        try:
            self.library.maybe_rescan(min_gap=0)
        except Exception:  # noqa: BLE001
            pass
        print(f"[explorer] 이름 바뀜: {old} → {new} (재생목록 {n}곳)", file=sys.stderr, flush=True)

    def open_explorer(self) -> None:
        """통영상 탐색기를 따로 도는 창으로 연다 (재생 중인 파일의 폴더, 그 파일을 골라 둠).

        썸네일·장면 미리보기를 만드는 일이 이 프로세스(재생 화면)와 섞이지 않게 explorer/ 는 다른 프로세스다.
        켜져 있으면 통로로 보내 바로 보이고, 없으면 띄운다. 이 함수는 기다리지 않는다 (재생이 끊기지 않게).
        """
        cur = self._current if (self._current and not is_url(self._current) and os.path.isfile(self._current)) else ""
        folder = os.path.dirname(cur) if cur else ""
        if self._explorer is None:
            self._explorer = ipc.ExplorerLauncher(self)
        self._explorer.open(folder, cur)
        self.statusBar().showMessage("통영상 탐색기를 여는 중…", 2500)

    def open_file_dialog(self) -> None:
        exts = " ".join(f"*{e}" for e in sorted(MEDIA_EXTENSIONS))
        path, _ = QFileDialog.getOpenFileName(self, "영상 파일 열기", "", f"영상 파일 ({exts});;모든 파일 (*)")
        if path:
            self.open_target(path)

    def open_target(self, target: str) -> None:
        target = target.strip()
        if not target:
            return
        if not is_url(target) and not Path(target).exists():
            QMessageBox.warning(self, APP_NAME, f"파일을 찾을 수 없습니다:\n{target}")
            return
        if not self._advancing and self.settings.q.value("view/side_autocollapse", True, type=bool):
            self.collapse_side(remember=False)          # 영상을 크게 (필요하면 옆 막대로 다시 펼침)
        self._current = target
        self._current_is_youtube = is_youtube_url(target)
        self.url_edit.setText(target)
        self.skipper.clear()
        self.thumbs.clear()
        self.preview.hide()
        self.banner.hide()
        self._last_clip = QApplication.clipboard().text().strip()
        self.set_vr(False)
        self._media_audio = (not is_url(target)) and Path(target).suffix.lower() in AUDIO_EXTENSIONS
        self._fit_pending = True       # 이 파일의 영상 크기를 처음 알게 되면 창을 한 번 맞춘다
        try:   # 음악 파일·소리만 재생 때 끈 영상 트랙을 되살린다 (안 그러면 다음 영상이 화면 없이 나옴).
            # 소리만 재생이어도 일단 켜서 연다: 소리 없는 영상에 vid=no 로 열면 mpv 가 '재생할 트랙 없음'으로 실패한다.
            self.player.mpv["vid"] = "auto"
        except Exception:  # noqa: BLE001
            pass
        self._cover_for = ""
        self.music.set_cover(None)
        self._apply_music_mode()
        self.settings.add_recent(target)
        self.search_panel.close_panel()
        if not self._from_playlist and self.playlists.active:
            self.playlists.stop()
        self._set_source("playlist" if self._from_playlist else ("library" if self._from_library else ""))
        self._client_step = 0
        self._retry_plan = None
        self._awaiting_resolve = False
        self._mpv_fallback = False
        self._refetching = False
        self._audio_retries = 0
        self._resume_at = 0.0
        self._pending_rs = None
        if self._current_is_youtube:
            self.lbl_title.setText("유튜브 정보 가져오는 중…")
            self.resolver.resolve(target)
        elif is_url(target):
            # 구글 드라이브, 비메오 등: yt-dlp 가 아는 주소면 앱 안에서 풀고, 모르면 mpv 가 직접 연다
            self.lbl_title.setText("영상 정보 가져오는 중…")
            self._show_loading("영상 주소를 확인하는 중…")
            self.resolver.resolve(target)
        else:
            self.resolver.cancel()
            # 드라이브에서 아직 다 받지 않은 파일: 묻지 않고 바로 재생 (앱이 조각으로 받아 넘긴다).
            # 예전엔 '내려받고 재생/그냥 재생' 을 묻고, 그냥 재생해도 mpv·ffprobe·미리보기가 같은 파일을 동시에 읽어 느렸다.
            cloud = bootstrap.is_cloud_file(target)
            self.lbl_title.setText("여는 중…")
            self._show_loading("드라이브에서 받아 오는 중…" if cloud else "여는 중…")
            self.player.play(target, cloud=cloud)
            self._cloud_timer.stop()
            self._cloud_job = None
            if cloud:
                self._cloud_probe = target       # 360 등 검사·속도 판단은 첫 화면이 나온 뒤에 (드라이브 읽기 다툼 방지)
                self.notify("드라이브 파일: 받아 오면서 바로 재생합니다. 수업 전에 끝까지 받아 두면 인터넷 없이도 재생됩니다",
                            7000, "끝까지 받아 두기", self._cloud_keep)
            else:
                self._cloud_probe = ""
                self._probe_local(target)
        self.player.setFocus()

    # ------------------------------------------------------------------ 옆 창 (펼치기·접기)
    # 2026-11-19 사용자 요청: 라이브러리 등 왼쪽 창은 필요할 때만 펼친다. 왼쪽 끝 세로 막대의 아이콘을 누르면
    # 그 창이 펼쳐지고 다시 누르면 접힌다. 한 번에 하나만 (탭 대신 막대로 고른다). 재생을 시작하면 기본으로 접힌다.
    def _build_side_rail(self) -> None:
        bar = QToolBar("옆 창", self)
        bar.setObjectName("siderail")
        bar.setMovable(False)
        bar.setFloatable(False)
        bar.setOrientation(Qt.Orientation.Vertical)
        bar.setIconSize(QSize(22, 22))
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        bar.toggleViewAction().setVisible(False)          # 오른쪽 클릭 메뉴로 막대 자체를 숨기지 못하게
        self.addToolBar(Qt.ToolBarArea.LeftToolBarArea, bar)
        self.side_rail = bar
        self._left_docks = {"library": self.dock_library, "playlist": self.dock_playlist, "autodl": self.dock_autodl}
        self._rail_acts: dict[str, QAction] = {}
        for key, ico, name, keys in (("library", "library", "라이브러리", " (⌘1)"), ("playlist", "list", "재생목록", ""),
                                      ("autodl", "autodl", "자동 받기", "")):
            a = QAction(icons.icon(ico, "#9a9daa", AMBER, 22), name, self)
            a.setCheckable(True)
            a.setToolTip(bootstrap.keys(f"{name}{keys} — 누르면 펼치고, 다시 누르면 접습니다"))
            a.triggered.connect(lambda _c=False, k=key: self.toggle_side(k))
            bar.addAction(a)
            self._rail_acts[key] = a
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        spacer.setStyleSheet("background: transparent;")
        bar.addWidget(spacer)
        a = QAction(icons.icon("download", "#9a9daa", AMBER, 22), "다운로드", self)
        a.setCheckable(True)
        a.setToolTip(bootstrap.keys("다운로드 진행 창 (⌘2) — 미리 받기·녹화 진행 상황"))
        a.triggered.connect(lambda _c=False: self._toggle_downloads())
        bar.addAction(a)
        self._rail_acts["downloads"] = a
        for d in (*self._left_docks.values(), self.dock_downloads):
            d.visibilityChanged.connect(lambda _v: QTimer.singleShot(0, self._update_rail))
        self._advancing = False     # 이전·다음·자동 다음 영상으로 넘어가는 중 (이땐 옆 창을 건드리지 않음)
        last = str(self.settings.q.value("view/side_panel", "library") or "")
        if last in self._left_docks:
            self.show_side(last, remember=False)
        else:
            self.collapse_side(remember=False)

    def toggle_side(self, key: str) -> None:
        d = self._left_docks[key]
        if d.isVisible() and not self._fullscreen:
            self.collapse_side()
        else:
            self.show_side(key)

    def show_side(self, key: str, remember: bool = True) -> None:
        """그 창 하나만 펼친다 (다른 왼쪽 창은 접는다)."""
        d = self._left_docks[key]
        if self._fullscreen:
            for o in self._left_docks.values():
                self._dock_state[o] = o is d
        else:
            for o in self._left_docks.values():
                if o is not d:
                    o.hide()
            d.show()
            d.raise_()
        if remember:
            self.settings.q.setValue("view/side_panel", key)
        QTimer.singleShot(0, self._update_rail)

    def collapse_side(self, remember: bool = True) -> None:
        for o in self._left_docks.values():
            if self._fullscreen:
                self._dock_state[o] = False
            else:
                o.hide()
        if remember:
            self.settings.q.setValue("view/side_panel", "")
        QTimer.singleShot(0, self._update_rail)

    def _toggle_downloads(self) -> None:
        if self.dock_downloads.isVisible():
            self.dock_downloads.hide()
        else:
            self._show_dock(self.dock_downloads)
        QTimer.singleShot(0, self._update_rail)

    def _update_rail(self) -> None:
        acts = getattr(self, "_rail_acts", {})
        for key, d in getattr(self, "_left_docks", {}).items():
            if key in acts:
                acts[key].setChecked(d.isVisible())
        if "downloads" in acts:
            acts["downloads"].setChecked(self.dock_downloads.isVisible())

    def _set_side_autocollapse(self, on: bool) -> None:
        self.settings.q.setValue("view/side_autocollapse", bool(on))
        self.notify("재생을 시작하면 옆 창을 접습니다" if on else "재생을 시작해도 옆 창을 그대로 둡니다")

    def _advance(self, fn) -> None:
        """이전·다음·자동 다음: 사용자가 펼쳐 둔 옆 창을 접지 않는다."""
        self._advancing = True
        try:
            fn()
        finally:
            self._advancing = False

    def open_external(self, path: str) -> None:
        """탐색기·Finder '연결 프로그램' 이나 이미 켜진 앱으로 넘겨받은 파일: 옆 창을 접고 창을 앞으로 가져와 재생."""
        print(f"[open] 바깥에서 연 파일: {path}", file=sys.stderr, flush=True)
        self.collapse_side(remember=False)
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        self.open_target(path)

    # ------------------------------------------------------------------ 클라우드(구글 드라이브 등) 파일
    # 적응형 드라이브 재생 (2026-11-19, 측정값은 player/cloud_stream.py 머리말):
    #   1) 열면 한 갈래 부분 읽기로 바로 첫 화면 (cloud_stream.CloudReader, 다른 읽기 없음)
    #   2) 길이를 알게 되면(file-loaded) 영상에 필요한 속도와 드라이브 부분 읽기 속도를 비교
    #   3) 모자라면: 맥은 첫 화면에서 잠깐 멈추고 빠른 길(clonefile)로 통째로 받은 뒤 그 자리부터 로컬로 재생,
    #      윈도우는 재생을 이어 가며 뒤에서 끝까지 받기 (중간에 잠깐씩 멈출 수 있음)
    def _cloud_full_rate(self) -> float:
        """맥 통째로 받기 속도 (바이트/초). 실측을 기억해 남은 시간 예상에 쓴다. 처음엔 12MB/s."""
        try:
            return max(1e6, float(self.settings.q.value("cloud/full_rate", 12e6)))
        except (TypeError, ValueError):
            return 12e6

    def _cloud_decide(self, path: str) -> None:
        """첫 화면 뒤: 드라이브 부분 읽기 속도로 끊김 없이 볼 수 있는지 판단한다."""
        if path != self._current or not self.player.cloud:
            return
        dur = float(self.player.property("duration", 0.0) or 0.0)
        try:
            size = os.path.getsize(path)
        except OSError:
            return
        if dur <= 0:
            return
        r = self.player.cloud.reader_for(path)
        have = r.rate() if r else 3e6                       # 드라이브 부분 읽기 실측 (바이트/초)
        fast = can_fetch_whole_fast() and bootstrap.is_cloud_placeholder(path)
        plan = cloud_plan(size, dur, have, self._cloud_full_rate(), fast)
        mbps = size / dur * 8 / 1e6
        print(f"[cloud] 필요 {mbps:.1f}Mbps, 드라이브 부분 읽기 {have * 8 / 1e6:.1f}Mbps → {plan}", file=sys.stderr)
        if plan == "fetch":
            self._cloud_fetch_whole(path, f"고화질 영상({mbps:.0f}Mbps)이라 드라이브에서 한 번에 받는 중…")
        elif plan == "stream_full" and r is not None:
            r.start_full()
            self._cloud_timer.start()
            self.notify(f"고화질 영상({mbps:.0f}Mbps)이라 인터넷에서 받는 속도가 빠듯합니다. 뒤에서 끝까지 받는 중이라 "
                        "처음 한 번은 잠깐씩 멈출 수 있습니다", 9000)

    def _cloud_keep(self) -> None:
        """지금 재생 중인 드라이브 파일을 끝까지 받아 둔다 (드라이브가 이 컴퓨터에 보관 → 인터넷 없이도 재생)."""
        path = self._current
        r = self.player.cloud.reader_for(path) if (self.player.cloud and path) else None
        if self._cloud_job:
            self.notify("이미 받는 중입니다")
            return
        if path and can_fetch_whole_fast() and bootstrap.is_cloud_placeholder(path):
            self._cloud_fetch_whole(path, "드라이브에서 끝까지 받는 중… (받는 동안 잠깐 멈춥니다)")
            return
        if r is None:
            self.notify("지금 받아 오면서 재생 중인 드라이브 파일이 없습니다")
            return
        r.start_full()
        self._cloud_timer.start()
        self.notify("끝까지 받아 두는 중입니다. 재생은 그대로 계속됩니다", 4000)

    def _cloud_fetch_whole(self, path: str, text: str) -> None:
        """맥: 재생을 잠깐 멈추고 드라이브 빠른 길로 통째로 받는다 (다른 읽기가 있으면 드라이브가 느린 길로 가서)."""
        r = self.player.cloud.reader_for(path) if self.player.cloud else None
        pos = float(self.player.property("time-pos", 0.0) or 0.0)
        try:
            self.player.mpv.pause = True
        except Exception:  # noqa: BLE001
            pass
        if r is not None:
            r.suspend()
        size = os.path.getsize(path)
        self._cloud_job = {"path": path, "pos": pos, "t0": time.monotonic(), "size": size, "text": text,
                           "est": size / self._cloud_full_rate()}
        self._cloud_timer.start()
        self._cloud_progress()
        cache = os.path.join(os.path.expanduser("~"), "Library", "Caches", "ClassPlayer")
        sig = self._cloud_sig

        def work() -> None:
            if r is not None:
                r.wait_idle(15)
            ok, secs, err = fetch_whole_fast(path, cache)
            sig.fetched.emit(path, bool(ok and not bootstrap.is_cloud_placeholder(path)), secs, err)

        threading.Thread(target=work, daemon=True).start()

    def _cloud_progress(self) -> None:
        job = self._cloud_job
        if job is not None:
            if job["path"] != self._current:
                return
            left = job["est"] - (time.monotonic() - job["t0"])
            mb = job["size"] / 1e6
            tail = f"약 {left:.0f}초 남음" if left > 1 else "거의 다 받았습니다"
            self._show_loading(f"{job['text']}\n{mb:.0f}MB · {tail}")
            return
        r = self.player.cloud.reader_for(self._current) if (self.player.cloud and self._current) else None
        if r is None or not r.full:
            self._cloud_timer.stop()
            return
        pct = int(r.fetched_fraction * 100)
        if pct >= 100:
            self._cloud_timer.stop()
            self.notify("드라이브 파일을 끝까지 받아 두었습니다. 이제 인터넷 없이도 재생됩니다", 6000)
        else:
            self.statusBar().showMessage(f"드라이브 파일 받아 두는 중… {pct}%", 2500)

    def _on_cloud_fetched(self, path: str, ok: bool, secs: float, err: str) -> None:
        job, self._cloud_job = self._cloud_job, None
        self._cloud_timer.stop()
        if job is None or path != self._current:
            return                                          # 그사이 다른 영상을 열었다 (받은 내용은 드라이브에 남음)
        self.loading.hide()
        if ok:
            if secs > 1:
                old = self._cloud_full_rate()
                self.settings.q.setValue("cloud/full_rate", 0.5 * old + 0.5 * (job["size"] / secs))
            # 이제 이 컴퓨터에 있는 파일: 그 자리부터 일반 파일로 다시 연다 (미리보기·검사도 이때)
            self.player.play(path, start=job["pos"])
            self._probe_local(path)
            self.notify(f"드라이브에서 다 받았습니다 ({secs:.0f}초). 이제 끊김 없이 재생합니다", 5000)
            return
        r = self.player.cloud.reader_for(path) if self.player.cloud else None
        if r is not None:
            r.resume()
            r.start_full()
            self._cloud_timer.start()
        try:
            self.player.mpv.pause = False
        except Exception:  # noqa: BLE001
            pass
        self.notify(f"한 번에 받지 못해 받아 오면서 재생합니다 ({err or '알 수 없는 오류'})", 7000)

    def _on_stream_resolved(self, rs) -> None:
        if rs.url != self._current:
            return
        self._awaiting_resolve = False
        if getattr(rs, "exhausted", False):
            self._retry_plan = []          # 앱 안에서 이미 모든 방식을 시도함 → 실패하면 바로 안내
        if getattr(rs, "client", "") and rs.height and rs.height < 720:
            self._lowq_note = f"유튜브가 고화질 주소를 거절해 {rs.height}p 로 재생합니다"
        how = "저장해 둔 주소" if self.resolver.last_from_cache else f"주소 확인 {self.resolver.last_seconds:.1f}초"
        self.statusBar().showMessage(f"유튜브: {how}", 6000)
        if getattr(self, "_retry_plan", None) is not None and rs.height and rs.height < 720:
            self._lowq_note = f"유튜브가 고화질 주소를 거절해 {rs.height}p 로 재생합니다"
        import time as _time
        self._pending_rs = rs
        wait = float(getattr(rs, "available_at", 0.0) or 0.0) - _time.time()
        if wait > 0.5:
            # 유튜브가 광고 길이만큼 새 주소를 막아 둔다 (지금 열리는 다른 주소도 없을 때) → 풀릴 때까지 기다렸다 연다
            self._show_loading(f"유튜브가 {wait:.0f}초 뒤에 영상을 보내 줍니다…")
            QTimer.singleShot(int(wait * 1000) + 300,
                              lambda r=rs: self._pending_rs is r and r.url == self._current and self._play_resolved(r))
        else:
            self._play_resolved(rs)
        self._on_title(rs.title)
        if rs.storyboards:
            self.thumbs.load_storyboard(rs.storyboards)
        vid = rs.video_id or youtube_video_id(rs.url)
        if vid and self.a_sponsor.isChecked():
            self.skipper.load(vid)

    def _play_resolved(self, rs) -> None:
        import time as _time
        self._pending_rs = None
        self._show_loading("영상을 불러오는 중…")
        start = getattr(self, "_resume_at", 0.0) or start_seconds(rs.url)   # 소리를 다시 받았으면 보던 자리부터
        self._resume_at = 0.0
        audio, later = rs.audio_url, getattr(rs, "audio_later", "")
        if later and rs.audio_later_at <= _time.time() + 1:
            audio, later = later, ""       # (저장해 둔 주소 등) 원래 소리가 이미 풀렸으면 처음부터 그것으로
        self.player.play_stream(rs.video_url, audio, title=rs.title, user_agent=rs.user_agent,
                                subtitles=rs.subtitles, start=start)
        if later:
            # 우선 바로 열리는 낮은 음질 소리로 틀고, 원래 소리가 풀리면 바꿔 낀다 (stream.ready_formats)
            delay = max(0.0, rs.audio_later_at - _time.time()) + 0.5
            QTimer.singleShot(int(delay * 1000),
                              lambda a=audio, u=later: self.player.upgrade_audio(a, u))

    def _on_stream_failed(self, url: str, message: str) -> None:
        if url != self._current:
            return
        self._awaiting_resolve = False
        # 앱 내부 풀기에 실패하면 mpv 가 직접 연다 (일반 영상 주소, 내장 ytdl 훅)
        if self._current_is_youtube:
            self.notify(f"유튜브 주소를 풀지 못했습니다 ({message}). 다른 방식으로 다시 시도합니다", 8000)
        self._show_loading("영상을 여는 중…")
        self._mpv_fallback = True
        self.player.play(url)
        if self._current_is_youtube:
            self._retry_storyboard(url)
        vid = youtube_video_id(url)
        if vid and self.a_sponsor.isChecked():
            self.skipper.load(vid)

    def _retry_storyboard(self, url: str) -> None:
        """다른 방법(mpv)으로 열었을 때도 탐색 미리보기를 쓸 수 있게 뒤에서 다시 주소를 풀어 본다."""
        self.resolver.prefetch(url)
        tries = {"n": 0}

        def poll() -> None:
            if url != self._current:
                return
            rs = self.resolver.cached(url)
            if rs is not None and rs.storyboards:
                self.thumbs.load_storyboard(rs.storyboards)
                return
            tries["n"] += 1
            if tries["n"] < 30:
                QTimer.singleShot(2000, poll)

        QTimer.singleShot(2000, poll)

    def _on_audio_failed(self) -> None:
        """유튜브 소리 주소만 거절돼 영상이 소리 없이 재생되는 중 → 주소를 새로 받아 보던 자리부터 다시 연다.

        2026-12-19 사용자 신고(0_FHPJIhNBw 소리 안 나옴): 받은 소리 주소가 작은 범위만 허락하고 실제 재생은 403.
        mpv 는 이때 오류로 끝내지 않고 영상만 틀며, 앱은 그 주소를 5시간 저장해 두어 다시 열어도 계속 소리가 없었다.
        """
        cur = self._current
        if not cur or not self._current_is_youtube or getattr(self, "_awaiting_resolve", False):
            return
        self.resolver.forget(cur)          # 거절된 주소를 저장해 두지 않는다
        self._audio_retries = getattr(self, "_audio_retries", 0) + 1
        print(f"[youtube] 소리 주소를 못 열었음 → 다시 받기 {self._audio_retries}번째", file=sys.stderr)
        if self._audio_retries > 2:
            self.notify("유튜브가 이 영상의 소리를 보내 주지 않습니다. 잠시 뒤 다시 시도해 주세요", 15000,
                        "다시 시도", lambda u=cur: self.open_target(u))
            return
        self._resume_at = float(self.player.property("time-pos") or 0.0)
        self.resolver.last_from_cache = False
        self._show_loading("소리를 불러오지 못해 다시 받는 중…")
        self.statusBar().showMessage("유튜브가 소리 주소를 거절해 새로 받습니다", 6000)
        self._awaiting_resolve = True
        if self._audio_retries == 1:
            self.resolver.resolve(cur, fresh=True)
        else:
            clients = (self.resolver.fallback_clients or [None])[0]
            self.resolver.resolve(cur, clients=clients) if clients else self.resolver.resolve(cur, fresh=True)

    def _on_load_failed(self, err: int) -> None:
        cur = self._current
        if not cur or getattr(self, "_awaiting_resolve", False):
            return      # 새 주소를 받는 중에 온 (이전 시도의) 실패 알림은 무시
        if self._current_is_youtube and self.resolver.last_from_cache and not getattr(self, "_refetching", False):
            # 저장해 둔 주소가 거절됨 (인터넷 연결이 바뀌었거나 만료) → 버리고 새로 받는다
            self._refetching = True
            self.resolver.forget(cur)
            self.resolver.last_from_cache = False
            self._show_loading("저장해 둔 주소가 만료되어 새로 확인하는 중…")
            self._awaiting_resolve = True
            self.resolver.resolve(cur)
            return
        if self._current_is_youtube and not getattr(self, "_mpv_fallback", False):
            # 유튜브가 주소를 거절(403)하는 일은 어린이용이 아니어도 때때로 생긴다. 받는 방식을 바꿔 가며 다시 연다:
            # ① 기본 방식으로 새로 ② (PO 토큰) mweb·web_safari ③ tv_simply ④ android_vr ⑤ web_embedded
            if getattr(self, "_retry_plan", None) is None:
                first = [] if getattr(self, "_refetching", False) else [None]
                self._retry_plan = first + list(self.resolver.fallback_clients)
                self._retry_total = len(self._retry_plan)
            if self._retry_plan:
                clients = self._retry_plan.pop(0)
                n = self._retry_total - len(self._retry_plan)
                self.resolver.forget(cur)
                self._show_loading(f"유튜브가 주소를 거절해 다른 방법으로 다시 여는 중… ({n}/{self._retry_total})")
                self._awaiting_resolve = True
                if clients is None:
                    self.resolver.resolve(cur, fresh=True)
                else:
                    self.resolver.resolve(cur, clients=clients)
                return
        if not is_url(cur) and self.player.cloud_target == cur:
            # 드라이브 방식(앱 조각 받기)으로 못 열었다 → mpv 가 파일을 직접 읽는 일반 방식으로 한 번 더
            print(f"[cloud] 드라이브 방식 실패 → 일반 방식으로 다시 ({err})", file=sys.stderr)
            self._show_loading("다른 방법으로 다시 여는 중…")
            self.player.play(cur, cloud=False)
            return
        self._refetching = False
        self.loading.hide()
        if self._current_is_youtube:
            self.resolver.forget(cur)
            self._retry_plan = None
            self.notify("유튜브가 지금 이 영상의 재생을 거절했습니다. 잠시 뒤 다시 시도해 주세요", 15000,
                        "다시 시도", lambda u=cur: self.open_target(u))
            self.statusBar().showMessage("계속 안 되면 '파일 › 유튜브에서 열기'로 브라우저에서 볼 수 있습니다", 15000)
        else:
            self.notify("영상을 열지 못했습니다. 인터넷 연결이나 파일을 확인해 주세요", 7000)
        if self.playlists.active:
            QTimer.singleShot(2500, self.playlist_next)      # 재생목록이면 다음 영상으로

    def _probe_local(self, path: str) -> None:
        ffprobe = self.ffprobe

        def work() -> None:
            self._probe.result.emit(path, probe_spherical(ffprobe, path))

        threading.Thread(target=work, daemon=True).start()

    def _on_probe_result(self, path: str, info: object) -> None:
        if path != self._current:
            return
        if getattr(info, "is_spherical", False) or getattr(info, "dual_stream", False):
            self._offer_proxy(path, info)
        if getattr(info, "projection", "") == "dfisheye" and getattr(info, "is_spherical", False):
            dual = bool(getattr(info, "dual_stream", False))
            if dual:
                self._show_loading("두 렌즈 영상을 합치는 중…")
            ffprobe = self.ffprobe

            def work(p=path, d=dual) -> None:
                self._stitch_sig.camera.emit(p, identify_camera(p, ffprobe), d)

            threading.Thread(target=work, daemon=True).start()
        elif getattr(info, "dual_stream", False):
            self._show_loading("두 렌즈 영상을 합치는 중…")
            self.player.set_dual_stream(True)
        if getattr(info, "is_spherical", False):
            self.set_vr(True, projection=info.projection, stereo=info.stereo)  # type: ignore[union-attr]
            self.statusBar().showMessage("360도 영상으로 감지되어 360도 모드를 켰습니다 (3 키로 끄기)", 6000)
        elif path.lower().endswith((".insv", ".insp")) and getattr(info, "video_streams", 1) == 1:
            self.notify("이 insv 파일에는 렌즈 하나의 영상만 들어 있습니다. 짝이 되는 _10_ 파일과 함께 Insta360 Studio로 합쳐 주세요", 9000)

    # ------------------------------------------------------------------ 재생목록
    def play_playlist(self, name: str, idx: int = 0) -> None:
        item = self.playlists.start(name, idx)
        if item is None:
            self.notify("재생목록이 비어 있습니다. 영상을 추가해 주세요", 4000)
            return
        self._open_playlist_item(item)

    # ------------------------------------------------------------------ 이전·다음 (출처를 따라)
    def _play_from_library(self, path: str) -> None:
        self._from_library = True
        try:
            self.open_target(path)
        finally:
            self._from_library = False

    def _set_source(self, source: str) -> None:
        self._source = source
        self.controls.set_nav(source)
        if getattr(self, "edge", None):
            self.edge.set_nav(source)
        self._update_source_ui()

    def _source_text(self) -> tuple[str, str, str]:
        """(종류, 배지 글, 안내) — 시안 A: 재생목록 = 앰버, 라이브러리 = 파랑."""
        if self._source == "playlist" and self.playlists.active:
            name = self.playlists.active
            pl = self.playlists.get(name)
            n = len(pl.items) if pl else 0
            i = self.playlists.index + 1
            return ("playlist", f"재생목록 · {name} · {i}/{n}",
                    f"재생목록 '{name}'의 {i}번째 영상을 재생 중 — 누르면 재생목록에서 보여 줍니다")
        if self._source == "library" and self._current:
            folder = self.library.folder_label(self._current)
            return ("library", f"라이브러리 · {folder}",
                    f"라이브러리 '{folder}' 폴더에서 재생 중 — 누르면 라이브러리에서 보여 줍니다")
        return ("", "", "")

    def _update_source_ui(self) -> None:
        kind, text, tip = self._source_text()
        self.controls.set_source_badge(kind, text, tip)
        if getattr(self, "edge", None):
            self.edge.set_source(kind, text)
        self.library.set_now_playing(self._current if kind == "library" else "")
        self._apply_tab_tips()

    def _reveal_source(self) -> None:
        """출처 배지를 누르면: 그 탭을 열고 재생 중인 줄로."""
        if self._source == "playlist" and self.playlists.active:
            self._show_dock(self.dock_playlist)
            self.playlist_panel.reveal_playing()
        elif self._source == "library":
            self._show_dock(self.dock_library)
            self.library.reveal(self._current)

    def play_next(self) -> None:
        self._advance(lambda: self._play_step(1))

    def play_prev(self) -> None:
        self._advance(lambda: self._play_step(-1))

    def _play_step(self, delta: int) -> None:
        """재생목록이면 목록 순서, 라이브러리에서 연 것이면 라이브러리에 보이는 순서로 이전·다음."""
        if self.playlists.active:
            (self.playlist_next if delta > 0 else self.playlist_prev)()
            return
        if self._source == "library" and self._current:
            nxt = self.library.neighbor(self._current, delta)
            if nxt:
                self._play_from_library(nxt)
            else:
                self.notify("라이브러리 목록의 " + ("마지막" if delta > 0 else "첫") + " 영상입니다", 3000)
            return
        self.notify("이전·다음은 재생목록이나 라이브러리에서 재생할 때 쓸 수 있어요", 3500)

    def _open_playlist_item(self, item) -> None:
        if not item.is_link and not Path(item.target).exists():
            self.notify(f"파일을 찾지 못해 건너뜁니다: {Path(item.target).name}", 4000)
            QTimer.singleShot(800, self.playlist_next)
            return
        self._from_playlist = True
        try:
            self.open_target(item.target)
        finally:
            self._from_playlist = False

    # ------------------------------------------------------------------ 반복
    REPEAT_ORDER = ("off", "one", "list")
    REPEAT_MSG = {"off": "반복 안 함", "one": "한 곡 반복: 지금 영상·음악을 끝나면 처음부터 다시 재생합니다",
                  "list": "목록 반복: 재생목록이 끝나면 처음부터 다시 재생합니다"}

    def cycle_repeat(self) -> None:
        i = self.REPEAT_ORDER.index(self._repeat_mode) if self._repeat_mode in self.REPEAT_ORDER else 0
        self.set_repeat_mode(self.REPEAT_ORDER[(i + 1) % len(self.REPEAT_ORDER)])

    def set_repeat_mode(self, mode: str, announce: bool = True) -> None:
        """한 곡 반복은 mpv loop-file(파일을 바꿔도 유지), 목록 반복은 재생목록 설정."""
        self._repeat_mode = mode
        try:
            self.player.mpv["loop-file"] = "inf" if mode == "one" else "no"
        except Exception:  # noqa: BLE001
            pass
        if self.playlists.repeat != (mode == "list"):
            self.playlists.set_options(repeat=(mode == "list"))
        self.settings.q.setValue("play/repeat_one", mode == "one")
        self.controls.set_repeat_mode(mode)
        if getattr(self, "edge", None):
            self.edge.set_repeat(mode)
        cb = self.playlist_panel.repeat
        cb.blockSignals(True)
        cb.setChecked(mode == "list")
        cb.blockSignals(False)
        if mode in self.a_repeat:
            self.a_repeat[mode].setChecked(True)
        if announce:
            extra = " (재생목록을 재생할 때 적용)" if mode == "list" and not self.playlists.active else ""
            self.notify(self.REPEAT_MSG[mode] + extra, 3500)

    def set_edge_panel(self, enabled: bool | None = None, edge: str | None = None) -> None:
        """가장자리 조작판 켜기·끄기와 위치(위·왼쪽·오른쪽)."""
        if enabled is not None:
            self.settings.q.setValue("mini/enabled", bool(enabled))
            self.a_edge.setChecked(bool(enabled))
            self.edge.set_enabled(bool(enabled))
            self.notify("가장자리 조작판을 켰습니다 — 마우스를 화면 가장자리 끝으로 밀면 나옵니다" if enabled
                        else "가장자리 조작판을 껐습니다 (보기 메뉴에서 다시 켤 수 있어요)", 4000)
        if edge is not None:
            self.settings.q.setValue("mini/edge", edge)
            if edge in self.a_edge_pos:
                self.a_edge_pos[edge].setChecked(True)
            self.edge.set_edge(edge)

    def _on_list_repeat_box(self, on: bool) -> None:
        """재생목록 창의 '목록 반복' 체크 → 같은 반복 상태로."""
        self.set_repeat_mode("list" if on else "off")

    def playlist_next(self) -> None:
        if not self.playlists.active:
            self.notify("재생목록을 재생 중일 때 다음 영상으로 넘어갈 수 있습니다", 3000)
            return
        item = self.playlists.next()
        if item is None:
            self.playlists.stop()
            self.notify("재생목록을 끝까지 재생했습니다", 4000)
            return
        self._open_playlist_item(item)

    def playlist_prev(self) -> None:
        if not self.playlists.active:
            return
        item = self.playlists.prev()
        if item is not None:
            self._open_playlist_item(item)

    def _on_eof(self) -> None:
        if self.playlists.active and not self._fullscreen_seeking():
            QTimer.singleShot(600, lambda: self._advance(self.playlist_next))

    def _fullscreen_seeking(self) -> bool:
        return self.controls.slider.isSliderDown()

    def _refresh_playlist_hud(self) -> None:
        name, i = self.playlists.active, self.playlists.index
        p = self.playlists.get(name) if name else None
        if p and i >= 0:
            self.hud_pl.setText(f"{name} {i + 1}/{len(p.items)}")
            self.hud_pl.show()
        else:
            self.hud_pl.hide()
        self._refresh_hud()

    def _add_current_to_playlist(self, name: str) -> None:
        if not self._current:
            self.notify("먼저 영상을 열어 주세요", 3000)
            return
        title = self.lbl_title.text() if is_url(self._current) else ""
        if self.playlists.add(name, self._current, title):
            self.notify(f"'{name}'에 추가했습니다", 2500)

    def _add_to_playlist_menu(self, target: str, title: str = "") -> None:
        """재생목록 고르기 메뉴를 띄워 추가한다 (목록이 하나면 바로)."""
        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QMenu
        names = self.playlists.names()
        if len(names) == 1:
            name = names[0]
        else:
            m = QMenu(self)
            acts = {m.addAction(n): n for n in names}
            m.addSeparator()
            a_new = m.addAction("새 재생목록 만들기…")
            a = m.exec(QCursor.pos())
            if a is None:
                return
            if a is a_new:
                from PySide6.QtWidgets import QInputDialog
                n, ok = QInputDialog.getText(self, "새 재생목록", "목록 이름", text=self.playlists.unique_name("새 목록"))
                if not ok:
                    return
                name = self.playlists.create(n)
            else:
                name = acts[a]
        if self.playlists.add(name, target, title):
            self.playlist_panel.select_list(name)
            self.notify(f"'{name}'에 추가했습니다", 2500, "목록 보기", self.show_playlist)

    def show_playlist(self) -> None:
        self._show_dock(self.dock_playlist)

    def _library_menu(self, pos) -> None:
        from PySide6.QtWidgets import QMenu
        it = self.library.list.itemAt(pos)
        if it is None:
            return
        root = self.library.header_root(it)
        if root is not None:      # 폴더 제목 줄
            m = QMenu(self)
            a_fold = m.addAction("펼치기" if root in self.library._collapsed else "접기")  # noqa: SLF001
            a_open = m.addAction("폴더 열기")
            a_rm = m.addAction("라이브러리에서 이 폴더 빼기") if self.library.is_library_folder(root) else None
            a = m.exec(self.library.list.viewport().mapToGlobal(pos))
            if a is a_fold:
                self.library.toggle_collapsed(root)
            elif a is a_open:
                self._open_folder(Path(root))
            elif a is not None and a is a_rm:
                self.library.remove_folder(root)
            return
        path = str(it.data(Qt.ItemDataRole.UserRole) or "")
        m = QMenu(self)
        a_play = m.addAction("재생")
        a_pl = m.addAction("재생목록에 추가")
        a_reveal = m.addAction("폴더에서 보기")
        a = m.exec(self.library.list.viewport().mapToGlobal(pos))
        if a is a_play:
            self.open_target(path)
        elif a is a_pl:
            self._add_to_playlist_menu(path)
        elif a is a_reveal:
            reveal_in_folder(path)

    # ------------------------------------------------------------------ 큰 360 원본 → 가벼운 미리보기 파일
    PROXY_MIN_PIXELS = 3000 * 3000      # 렌즈 한쪽이 이보다 크면 (Insta360 X4/X5, DJI 원본 등)

    def _offer_proxy(self, path: str, info: object) -> None:
        """큰 360 원본을 열면 카메라가 같이 저장한 저해상도 파일(LRV/LRF)로 볼지 묻는다.

        2026-11-16 실측(맥, 2×3840² HEVC 130Mbps): mpv 가 두 렌즈를 풀고 합치는 속도가 초당 38~40장 정도로
        30fps 에 겨우 맞고, 7680×3840 한 장을 화면에 올릴 때마다 화면이 약 70ms 멈춘다(렉). 렌즈 해상도를
        줄여 합치는 방법은 풀기가 병목이라 오히려 더 밀렸다. 카메라가 만든 가벼운 파일이 가장 확실하다.
        """
        if is_url(path):
            return
        w, h = int(getattr(info, "width", 0) or 0), int(getattr(info, "height", 0) or 0)
        streams = int(getattr(info, "video_streams", 1) or 1)
        if w * h * streams < self.PROXY_MIN_PIXELS * (2 if streams > 1 else 1):
            return
        proxy = find_proxy_file(path)
        if not proxy:
            return
        self.notify(f"큰 360 원본이라 끊길 수 있습니다. 카메라가 함께 저장한 가벼운 파일({Path(proxy).suffix[1:].upper()})로 "
                    "볼까요? (화질은 낮지만 부드럽습니다)", 15000,
                    "가볍게 보기", lambda p=proxy: self.open_target(p), "원본 그대로", None)

    # ------------------------------------------------------------------ 360 이음새 (두 렌즈)
    def _stitch_key(self, cam) -> str:
        return "stitch/" + cam.key

    def _on_stitch_camera(self, path: str, cam, dual: bool) -> None:
        if path != self._current:
            return
        self._stitch_cam = cam
        if dual:
            self.player.set_dual_stream(True, order=cam.dual_stream_order)
        saved = self.settings.q.value(self._stitch_key(cam), "")
        params = None
        if saved:
            try:
                params = StitchParams.from_json(str(saved))
            except Exception:  # noqa: BLE001
                params = None
        self._apply_stitch(params or cam.defaults.copy(), save=False)
        if self._stitch_dialog is not None:
            self._stitch_dialog.set_camera(cam.label)
        if params is None and not bootstrap.is_cloud_file(path):
            # 이 카메라를 처음 본다: 뒤에서 자동으로 맞춘다
            QTimer.singleShot(1500, lambda p=path: self.auto_stitch(user=False, path=p))

    def _apply_stitch(self, params: StitchParams, save: bool = True) -> None:
        self.player.vr.stitch = params.copy()
        self.player.update()
        if self._stitch_dialog is not None:
            self._stitch_dialog.set_params(params)
        if save and self._stitch_cam is not None:
            self.settings.q.setValue(self._stitch_key(self._stitch_cam), params.to_json())

    def open_stitch_dialog(self) -> None:
        if self.player.vr.projection != "dfisheye" or not self.player.vr_enabled:
            self.notify("두 렌즈(듀얼 피쉬아이) 360 영상을 열면 이음새를 맞출 수 있습니다 (insv, lrv, OSV, LRF 등)", 5000)
            return
        if self._stitch_dialog is None:
            d = StitchDialog(self)
            d.params_changed.connect(lambda p: self._apply_stitch(p, save=True))
            d.auto_requested.connect(lambda: self.auto_stitch(user=True))
            d.reset_requested.connect(self._reset_stitch)
            self._stitch_dialog = d
        d = self._stitch_dialog
        d.set_camera(self._stitch_cam.label if self._stitch_cam else "알 수 없음 (일반 듀얼 피쉬아이)")
        d.set_params(self.player.vr.stitch)
        d.set_busy(self._stitch_busy)
        d.show()
        d.raise_()

    def _reset_stitch(self) -> None:
        cam = self._stitch_cam
        if cam is not None:
            self.settings.q.remove(self._stitch_key(cam))
        self._apply_stitch(cam.defaults.copy() if cam else StitchParams(), save=False)
        if self._stitch_dialog is not None:
            self._stitch_dialog.set_status("카메라 기본값으로 되돌렸습니다")

    def auto_stitch(self, user: bool = True, path: str | None = None) -> None:
        path = path or self._current
        if not path or is_url(path) or path != self._current or self._stitch_busy:
            return
        if not self.ffmpeg:
            return
        cam = self._stitch_cam
        start = self.player.vr.stitch.copy()
        dual = self.player.dual_stream
        order = cam.dual_stream_order if (cam and dual) else None
        dur = float(self.player.property("duration", 0.0) or 0.0)
        ffmpeg = self.ffmpeg
        self._stitch_busy = True
        if self._stitch_dialog is not None:
            self._stitch_dialog.set_busy(True)
            self._stitch_dialog.set_status("영상 세 장면을 비교하는 중… (몇 초 걸립니다)")
        if user:
            self.statusBar().showMessage("360 이음새를 자동으로 맞추는 중…", 5000)

        def work() -> None:
            try:
                frames = grab_frames(ffmpeg, path, dur, order, tile=384)
                if len(frames) < 1:
                    raise RuntimeError("장면을 꺼내지 못했습니다")
                res, first, final = auto_align(start, frames)
                res.blend = start.blend
                self._stitch_sig.aligned.emit(path, res, first, final, user)
            except Exception as e:  # noqa: BLE001
                self._stitch_sig.failed.emit(path, str(e))

        threading.Thread(target=work, daemon=True).start()

    def _on_stitch_aligned(self, path: str, params, first: float, final: float, user: bool) -> None:
        self._stitch_busy = False
        if self._stitch_dialog is not None:
            self._stitch_dialog.set_busy(False)
        if path != self._current:
            return
        better = (1 - final / first) * 100 if first > 0 else 0.0
        self._apply_stitch(params, save=True)
        msg = f"360 이음새를 자동으로 맞췄습니다 (어긋남 {better:.0f}% 줄임)" if better > 1 else "이미 잘 맞아 있어 바꾸지 않았습니다"
        if self._stitch_dialog is not None:
            self._stitch_dialog.set_status(msg + f" · 화각 {(params.fov_front + params.fov_back) / 2:.1f}°")
        self.notify(msg, 6000, "조절하기", self.open_stitch_dialog)

    def _on_stitch_failed(self, path: str, msg: str) -> None:
        self._stitch_busy = False
        if self._stitch_dialog is not None:
            self._stitch_dialog.set_busy(False)
            self._stitch_dialog.set_status("자동 맞추기 실패: " + msg)

    # ------------------------------------------------------------------ 영상 위 상태 표시(HUD)
    def _refresh_hud(self) -> None:
        vr_on = self.player.vr_enabled
        v = self.player.vr
        self.hud_vr.setText(f"360° · 시야 {math.degrees(v.fov):.0f}°" if vr_on else "")
        self.hud_vr.setVisible(vr_on)
        any_shown = any(not w.isHidden() for w in (self.hud_rec, self.hud_pl, self.hud_vr, self.hud_subs, self.hud_codec, self.hud_speed))
        self.hud.adjustSize()
        self.hud.setVisible(any_shown and (bool(self._current) or not self.hud_rec.isHidden()))
        self.hud.raise_()
        self.compass.setVisible(vr_on)
        if vr_on:
            self.compass.set_view(v.yaw, v.fov)
            self.compass.move(self.stage.width() - self.compass.width() - 16, 14)
            self.compass.raise_()

    def _show_hud_info(self) -> None:
        """파일을 연 직후 몇 초 동안 코덱·해상도·디코딩 방식을 보여 준다."""
        if self._music_on:      # 음악 화면에는 영상 정보 알약을 띄우지 않는다
            return
        w, h = self.player.video_size
        codec = self._codec.split(" ")[0].upper() if self._codec else ""
        if not codec:
            return
        hw = "하드웨어" if self._hwdec and self._hwdec != "no" else "소프트웨어"
        self.hud_codec.setText(" · ".join(x for x in (codec, f"{w}×{h}" if w else "", hw) if x))
        self.hud_codec.show()
        self._refresh_hud()
        self._hud_timer.start()

    def _hide_hud_info(self) -> None:
        self.hud_codec.hide()
        self._refresh_hud()

    def _show_speed_hud(self, speed: float) -> None:
        self.hud_speed.setText(f"{speed:g}×")
        self.hud_speed.setVisible(abs(speed - 1.0) > 1e-3)
        self._refresh_hud()

    # ------------------------------------------------------------------ 유튜브 로딩
    def _on_resolve_started(self, url: str) -> None:
        if self.resolver.cached(url):
            self._show_loading("영상을 여는 중…")
        else:
            self._show_loading("유튜브에서 영상 주소를 확인하는 중… (1/2)\n보통 3~5초 걸립니다")

    def _on_url_typed(self, text: str) -> None:
        t = text.strip()
        prev = getattr(self, "_url_prev_text", "")
        self._url_prev_text = t
        if is_youtube_url(t):
            self.resolver.prefetch(t)
        # 입력칸에 링크를 붙여넣은 경우(한 번에 긴 글이 들어옴)는 바로 재생한다
        pasted = len(t) - len(prev) > 10 and t == QApplication.clipboard().text().strip()
        if pasted and is_url(t) and t != self._current:
            QTimer.singleShot(0, lambda u=t: self.open_target(u))

    # ------------------------------------------------------------------ 녹화 · 녹음
    def _record_source(self) -> tuple[str, bool]:
        """(원본, 링크 여부). 녹화할 수 없으면 ('', False)."""
        cur = self._current
        if not cur:
            return "", False
        if is_url(cur):
            return cur, True
        return (cur, False) if Path(cur).exists() else ("", False)

    def _on_subs_changed(self, on: bool) -> None:
        self.controls.set_subs(on)
        self.hud_subs.setVisible(on)
        self._refresh_hud()

    def _rec_running(self) -> bool:
        return any(j.is_running() for j in getattr(self, "_rec_jobs", []))

    def _update_rec_status(self) -> None:
        import time as _t
        jobs = [j for j in getattr(self, "_rec_jobs", []) if j.is_running()]
        if not jobs:
            self._rec_timer.stop()
            self.hud_rec.hide()
            self.controls.set_recording(False)
            self._refresh_hud()
            return
        sec = int(_t.time() - self._rec_t0)
        txt = f"● 녹화 중 {sec // 60}:{sec % 60:02d}"
        self.hud_rec.setText(txt)
        self.hud_rec.show()
        self.controls.set_recording(True, f"{txt} · 끝나면 다시 녹화할 수 있습니다")
        self._refresh_hud()

    def open_record_dialog(self) -> None:
        if self._rec_running():
            self.controls.set_recording(True)
            self._show_dock(self.dock_downloads)
            self.notify("녹화가 진행 중입니다. 끝난 뒤 다시 녹화할 수 있습니다 (진행 상황은 오른쪽 '다운로드' 창)", 5000)
            return
        src, is_link = self._record_source()
        if not src:
            self.notify("먼저 영상을 열어 주세요. 열려 있는 영상의 전체나 일부를 파일로 저장합니다")
            return
        if self._rec_dialog is not None:
            self._rec_dialog.show()
            self._rec_dialog.raise_()
            self._rec_dialog.activateWindow()
            return
        title = self.lbl_title.text() or Path(src).stem
        dur = float(self.player.property("duration", 0.0) or 0.0)
        pos = float(self.player.property("time-pos", 0.0) or 0.0)
        local_video = not is_link and Path(src).suffix.lower() not in AUDIO_EXTENSIONS
        dlg = RecordDialog(self, title=title, duration=dur, position=pos, is_link=is_link,
                           is_local_video=local_video, out_dir=self.settings.download_dir)
        dlg.set_position_source(lambda: float(self.player.property("time-pos", 0.0) or 0.0))
        dlg.marks_changed.connect(self.controls.set_marks)
        dlg.start_requested.connect(lambda opts, s=src, link=is_link, t=title, d=dur: self._start_record(s, link, t, d, opts))
        dlg.finished.connect(lambda _r: setattr(self, "_rec_dialog", None))
        dlg.destroyed.connect(lambda *_: self.controls.set_marks(None, None))
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._rec_dialog = dlg
        dlg.show()
        dlg._changed()

    def _on_range_edited(self, a: float, b: float) -> None:
        if self._rec_dialog is None:
            self.open_record_dialog()
        if self._rec_dialog is not None:
            self._rec_dialog.set_range(a, b)

    def _on_range_context(self, t: float, pos) -> None:
        from PySide6.QtWidgets import QMenu
        if not self._current:
            return
        m = QMenu(self)
        a_s = m.addAction(f"여기({fmt_time(t)})를 녹화 시작으로")
        a_e = m.addAction(f"여기({fmt_time(t)})를 녹화 끝으로")
        m.addSeparator()
        a_go = m.addAction("이 위치로 이동")
        a = m.exec(pos)
        if a is a_go:
            self.player.seek_absolute(t)
            return
        if a not in (a_s, a_e):
            return
        if self._rec_dialog is None:
            self.open_record_dialog()
        d = self._rec_dialog
        if d is None:
            return
        if a is a_s:
            end = d.t_end.seconds()
            d.set_range(t, end if end > t else t + 30)
        else:
            start = d.t_start.seconds()
            d.set_range(start if start < t else max(0.0, t - 30), t)

    def _mark_now(self, start: bool) -> None:
        if self._rec_dialog is None:
            self.open_record_dialog()
        if self._rec_dialog is not None:
            (self._rec_dialog.set_start_now if start else self._rec_dialog.set_end_now)()
            self.notify("녹화 구간 시작을 지금 위치로 정했습니다" if start else "녹화 구간 끝을 지금 위치로 정했습니다", 2000)

    def _start_record(self, src: str, is_link: bool, title: str, duration: float, o: dict) -> None:
        if self._rec_running():
            self.notify("이미 녹화가 진행 중입니다", 4000)
            return
        out_dir = self.settings.download_dir
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        a, b, audio = o.get("start"), o.get("end"), bool(o.get("audio"))
        if is_link:
            if not self.ffmpeg:
                self.notify("ffmpeg 를 찾지 못해 링크 영상을 녹화할 수 없습니다", 6000)
                return
            job = make_url_record_job(src, title, out_dir, start=a, end=b, audio=audio, ffmpeg=self.ffmpeg,
                                      js_runtime=self.js_runtime, remove_sponsors=self.a_sponsor.isChecked(),
                                      sponsor_categories=tuple(self.settings.sponsorblock_categories),
                                      pot_cli=self.pot_cli)
        else:
            if not self.ffmpeg:
                self.notify("ffmpeg 를 찾지 못해 녹화할 수 없습니다", 6000)
                return
            job = LocalRecordJob(LocalRecordRequest(src=src, out_dir=out_dir, title=title or Path(src).stem,
                                                    start=a, end=b, audio=audio, accurate=bool(o.get("accurate")),
                                                    duration=duration, ffmpeg=self.ffmpeg))
        job.finished.connect(self._on_record_finished)
        job.failed.connect(lambda m: self.notify(f"녹화 실패: {m}", 9000) if m != "취소됨" else None)
        import time as _t
        self._rec_jobs = [j for j in getattr(self, "_rec_jobs", []) if j.is_running()] + [job]
        self._rec_t0 = _t.time()
        if not hasattr(self, "_rec_timer"):
            self._rec_timer = QTimer(self)
            self._rec_timer.setInterval(1000)
            self._rec_timer.timeout.connect(self._update_rec_status)
        self.downloads.add_job(job)
        self._rec_timer.start()
        self._update_rec_status()
        self._show_dock(self.dock_downloads)
        kind = "녹음" if audio else "녹화"
        span = "전체" if a is None else f"{fmt_time(a)} ~ {fmt_time(b or 0)}"
        self.notify(f"{kind}을 시작했습니다 ({span}). 진행 상황은 오른쪽 '다운로드' 창에 보입니다", 4500)
        if self._rec_dialog is not None:
            self._rec_dialog.close()

    def _on_record_finished(self, path: str) -> None:
        QTimer.singleShot(200, self._update_rec_status)
        if not path:
            return
        self.library.rescan()
        # 방금 녹화·녹음한 것을 바로 재생목록에 넣을 수 있게
        self.notify(f"저장했습니다: {Path(path).name}", 12000, "재생목록에 추가",
                    lambda p=path: self._add_to_playlist_menu(p),
                    "폴더 열기", lambda p=path: reveal_in_folder(p))
        self._last_saved = path

    def _open_in_browser(self) -> None:
        if self._current and is_url(self._current):
            QDesktopServices.openUrl(QUrl(self._current))
        else:
            self.notify("유튜브 등 링크 영상을 열었을 때 쓸 수 있습니다", 3000)

    def open_save_folder(self) -> None:
        d = Path(self.settings.download_dir)
        d.mkdir(parents=True, exist_ok=True)
        last = getattr(self, "_last_saved", "")
        if last and Path(last).exists():
            reveal_in_folder(last)
        else:
            self._open_folder(d)

    def show_recordings(self) -> None:
        self._show_dock(self.dock_library)
        self.library.set_filter("rec")

    # ------------------------------------------------------------------ 업데이트
    def _auto_check_update(self) -> None:
        import time as _time
        last = float(self.settings.q.value("last_update_check", 0) or 0)
        if _time.time() - last < 20 * 3600:
            return
        self.settings.q.setValue("last_update_check", _time.time())
        self.check_update(silent=True)

    def check_update(self, silent: bool = False) -> None:
        self._update_silent = silent
        if not silent:
            self.statusBar().showMessage("업데이트 확인 중…", 3000)
        self.updater.check()

    def _on_update_checked(self, info, err: str) -> None:
        if info is None:
            if not self._update_silent:
                QMessageBox.warning(self, "업데이트 확인", f"새 버전을 확인하지 못했습니다.\n인터넷 연결을 확인해 주세요.\n\n({err})")
            return
        if not is_newer(info.version):
            if not self._update_silent:
                QMessageBox.information(self, "업데이트 확인", f"지금 최신 버전을 쓰고 있습니다 (v{__version__}).")
            return
        self._release = info
        if self._update_silent:
            self.notify(f"새 버전 {info.version} 이 나왔습니다", 15000, "업데이트", self._ask_update)
        else:
            self._ask_update()

    def _ask_update(self) -> None:
        info = self._release
        if info is None:
            return
        notes = info.notes.strip()
        if len(notes) > 900:
            notes = notes[:900] + "…"
        box = QMessageBox(self)
        box.setWindowTitle("업데이트")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(f"<b>새 버전 {info.version}</b> 이 있습니다. (지금 v{__version__})")
        auto = can_self_install() and bool(info.asset_url)
        box.setInformativeText(("지금 받아서 설치하면 앱이 잠깐 닫혔다가 새 버전으로 다시 열립니다."
                                if auto else "다운로드 페이지를 엽니다. 받은 zip 을 풀어 기존 앱과 바꿔 주세요.")
                               + (f"\n\n바뀐 점:\n{notes}" if notes else ""))
        b_go = box.addButton("지금 업데이트" if auto else "다운로드 페이지 열기", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("나중에", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(b_go)
        box.exec()
        if box.clickedButton() is not b_go:
            return
        if not auto:
            QDesktopServices.openUrl(QUrl(info.page or RELEASES_PAGE))
            return
        dlg = QProgressDialog("새 버전 받는 중…", "취소", 0, 100, self)
        dlg.setWindowTitle("업데이트")
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.canceled.connect(self.updater.cancel)
        dlg.show()
        self._update_dialog = dlg
        self.updater.download_and_prepare(info)

    def _on_update_progress(self, pct: int, text: str) -> None:
        if self._update_dialog is not None:
            self._update_dialog.setValue(pct)
            self._update_dialog.setLabelText(text)

    def _on_update_prepared(self, new: str) -> None:
        if self._update_dialog is not None:
            self._update_dialog.close()
            self._update_dialog = None
        if self.downloads.has_running():
            r = QMessageBox.question(self, "업데이트", "받는 중이거나 녹화 중인 작업이 있습니다. 취소하고 업데이트할까요?")
            if r != QMessageBox.StandardButton.Yes:
                self.notify("업데이트 준비가 끝났습니다. 다음에 '업데이트 확인'을 누르면 설치합니다", 6000)
                return
        try:
            self.updater.launch_installer(new)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "업데이트", f"설치를 시작하지 못했습니다: {e}")
            return
        self.notify("새 버전으로 바꾸는 중입니다. 잠시 후 다시 열립니다", 3000)
        self.settings.q.sync()
        # 종료가 어디선가 걸려도 업데이트가 막히지 않게: 10초 뒤에는 무조건 프로세스를 끝낸다
        guard = threading.Timer(10.0, lambda: os._exit(0))
        guard.daemon = True
        guard.start()
        QTimer.singleShot(400, QApplication.instance().quit)

    def _on_update_failed(self, msg: str) -> None:
        if self._update_dialog is not None:
            self._update_dialog.close()
            self._update_dialog = None
        QMessageBox.warning(self, "업데이트", f"업데이트를 받지 못했습니다.\n{msg}")

    # ------------------------------------------------------------------ 오류 신고
    BUG_REPORT_URL = ("https://script.google.com/macros/s/AKfycbxsRD7vRlEP9oKlvlDDPww8cYaDadTTIp1KrqYWSVU5qE5_"
                      "gUh3bNUskBhHDlXH6FskvA/exec")

    def _screen_name(self) -> str:
        """오류 신고에 붙이는 현재 화면 이름. 파일 이름·링크 같은 개인 정보는 넣지 않는다."""
        if self._rec_dialog is not None:
            return "녹화 창"
        if not self._current:
            return "시작 화면"
        kind = "유튜브 재생" if self._current_is_youtube else ("링크 재생" if is_url(self._current) else "파일 재생")
        extra = [x for x, on in (("360도", self.player.vr_enabled), ("전체화면", self._fullscreen),
                                 ("소리만", self._audio_only)) if on]
        return " · ".join([kind] + extra)

    def report_bug(self) -> None:
        q = urllib.parse.urlencode({"app": "class-player", "v": __version__, "where": self._screen_name()})
        QDesktopServices.openUrl(QUrl(f"{self.BUG_REPORT_URL}?{q}"))
        self.statusBar().showMessage("브라우저에서 오류 신고 화면을 열었습니다", 4000)

    def _show_loading(self, text: str) -> None:
        self.loading.setText(text)
        self.loading.adjustSize()
        self.loading.move((self.stage.width() - self.loading.width()) // 2, (self.stage.height() - self.loading.height()) // 2)
        self.loading.show()
        self.loading.raise_()

    def _on_buffering(self, on: bool) -> None:
        if on and self._current:
            self._show_loading("버퍼링 중… 잠시 기다려 주세요")
        elif self.loading.isVisible() and not on:
            self.loading.hide()

    def notify(self, text: str, msec: int = 3500, button: str = "", callback=None,
               button2: str = "", callback2=None) -> None:
        self.toast.show_message(text, msec, button, callback, button2, callback2)
        self.statusBar().showMessage(text, msec)

    def _on_file_loaded(self, path: str) -> None:
        self.loading.hide()
        self._refetching = False
        if getattr(self, "_lowq_note", ""):
            self.notify(self._lowq_note, 6000)
            self._lowq_note = ""
        self._retry_plan = None
        if self._cloud_probe and self._cloud_probe == self._current:
            p = self._cloud_probe
            self._cloud_probe = ""
            QTimer.singleShot(1500, lambda: self._cloud_decide(p))
            QTimer.singleShot(4000, lambda: p == self._current and not self._cloud_job and self._probe_local(p))
        self._update_info()
        QTimer.singleShot(600, self._show_hud_info)
        if self.player.display_sync and not self.player.sync_fallback and not self._sync_known_bad():
            self._start_sync_watch()
        tracks = self.player.property("track-list", []) or []
        real_video = any(t.get("type") == "video" and not t.get("albumart") and not t.get("image") for t in tracks)
        if not real_video and any(t.get("type") == "audio" for t in tracks):
            self._media_audio = True
        elif real_video:
            self._media_audio = False
        has_audio = any(t.get("type") == "audio" for t in tracks)
        if self._audio_only and not has_audio and real_video:
            self.a_audio_only.setChecked(False)
            self.toggle_audio_only(False)
            self.notify("이 영상에는 소리가 없어 화면을 보여 줍니다 (소리만 재생 끔)", 5000)
        elif self._audio_only or self._media_audio:
            self.player.mpv["vid"] = "no"     # 표지 그림은 mpv 가 아니라 음악 화면이 그린다
        self._apply_music_mode()
        self.player.add_pending_subtitles()
        if self._current and not is_url(self._current):
            dur = float(self.player.property("duration", 0.0) or 0.0)
            self.thumbs.load_local(self._current, dur)

    # ------------------------------------------------------------------ 탐색 미리보기
    def _on_preview_hover(self, t: float, x) -> None:
        self._preview_t = t
        slider = self.controls.slider
        if x is None:   # 드래그 중: 현재 핸들 위치
            frac = slider.value() / max(1, slider.maximum())
            x = int(frac * slider.width())
        anchor = slider.mapToGlobal(QPoint(x, 0))
        self.preview.show_at(self.thumbs.thumbnail(t), t, anchor, self.thumbs.has_source(), self.thumbs.note)

    def _refresh_preview(self) -> None:
        if self.preview.isVisible():
            self._on_preview_hover(self._preview_t, None if self.controls.slider.isSliderDown() else
                                   self.preview.geometry().center().x() - self.controls.slider.mapToGlobal(QPoint(0, 0)).x())

    # ------------------------------------------------------------------ 클립보드
    def play_from_clipboard(self) -> None:
        text = QApplication.clipboard().text().strip()
        typed = self.url_edit.text().strip()
        if typed and self._is_search_text(typed) and self.url_edit.hasFocus() or \
                (typed and self._is_search_text(typed) and not is_url(text)):
            self.search_youtube(typed)       # 입력칸에 검색어를 쓴 경우
            return
        if is_url(text) or (text and Path(text).exists()):
            self.open_target(text)
        elif typed and typed != self._current and (is_url(typed) or Path(typed).exists()):
            self.open_target(typed)
        else:
            self.statusBar().showMessage("복사해 둔 링크가 없습니다. 유튜브에서 주소를 복사한 뒤 눌러 주세요.", 5000)

    def _on_app_state(self, state) -> None:
        if state == Qt.ApplicationState.ApplicationActive:
            self._check_clipboard()
            self.library.maybe_rescan()        # 다른 프로그램에서 폴더에 파일을 넣고 돌아왔을 때

    def _check_clipboard(self) -> None:
        text = QApplication.clipboard().text().strip()
        if text and text != self._last_clip and is_youtube_url(text) and text != self._current:
            self._last_clip = text
            self.banner.offer(text)
            self.resolver.prefetch(text)   # 누르기 전에 미리 주소를 풀어 둔다

    def _banner_play(self, url: str) -> None:
        self.banner.hide()
        self.open_target(url)

    def _banner_download(self, url: str) -> None:
        self.banner.hide()
        self.url_edit.setText(url)
        self.open_download_dialog()

    def _on_title(self, title: str) -> None:
        self.lbl_title.setText(title)
        if getattr(self, "edge", None):
            self.edge.set_title(title)
        if self._music_on:
            self._refresh_music_info()
        self.setWindowTitle(f"{APP_NAME} — {title}" if title else APP_NAME)

    def _on_hwdec(self, hw: str) -> None:
        if hw == "no" and self._hwdec and self._hwdec != "no" and self.player.hwdec_errors:
            # 그래픽 카드 디코딩이 실패해 mpv 가 CPU 로 바꿨다 (큰 영상이면 끊길 수 있다)
            self.notify("그래픽 카드로 영상을 풀지 못해 CPU 로 바꿨습니다. 끊기면 설정 › 영상 풀기 방식에서 "
                        "다른 방식을 골라 보세요.", 9000, "방식 고르기", self._popup_hwdec_menu)
        self._hwdec = hw
        self._update_info()

    def _on_hwdec_error(self, n: int) -> None:
        if n == 1:
            print(f"[hwdec] 하드웨어 디코딩 오류 ({self._hwdec or '?'})", file=sys.stderr)
        if n == 3:      # 한두 번은 영상 자체 손상일 수 있어 세 번째에 알린다
            self.notify("그래픽 카드가 영상을 푸는 중 오류가 났습니다 (화면이 번질 수 있음). "
                        "계속되면 설정 › 영상 풀기 방식을 바꿔 보세요.", 9000, "방식 고르기", self._popup_hwdec_menu)

    def _popup_hwdec_menu(self) -> None:
        from PySide6.QtGui import QCursor
        self.m_hwdec.popup(QCursor.pos())

    def _set_display_sync(self, on: bool) -> None:
        self.settings.display_sync = on
        self.settings.q.remove("play/display_sync_bad")
        self.player.set_display_sync(on)
        self.notify("화면 박자 맞춤을 켰습니다 (모니터 주사율에 맞춰 내보냄)" if on else "화면 박자 맞춤을 껐습니다")

    def _sync_known_bad(self) -> bool:
        bad = str(self.settings.q.value("play/display_sync_bad", "") or "")
        P = self.player
        if bad and P.gl_renderer and bad == P.gl_renderer and P.display_sync and not P.sync_fallback:
            P.fall_back_sync("이 컴퓨터에서 전에 맞지 않았음")
            return True
        return False

    def _start_sync_watch(self) -> None:
        """화면 박자 맞춤 감시: 재생 1.5초째부터 1초마다 실제 재생 속도·화면 교체를 보고, 이 PC 에 안 맞으면 바로 끈다.

        한 번 안 맞았던 컴퓨터(그래픽 카드 이름)는 기억해 다음 실행부터 처음부터 영상 시계 방식으로 시작한다.
        """
        self._sync_watch = {"path": self._current, "t0": None, "p0": 0.0, "ticks": 0}
        if not hasattr(self, "_sync_timer"):
            self._sync_timer = QTimer(self)
            self._sync_timer.setInterval(500)
            self._sync_timer.timeout.connect(self._sync_tick)
        self._sync_timer.start()

    def _sync_tick(self) -> None:
        w = getattr(self, "_sync_watch", None)
        P = self.player
        if not w or w["path"] != self._current or not P.display_sync or P.sync_fallback or self._music_on:
            self._sync_timer.stop()
            return
        playing = not bool(P.property("pause", True)) and not bool(P.property("paused-for-cache", False))
        pos = float(P.property("time-pos", 0.0) or 0.0)
        if not playing:
            w["t0"] = None                               # 멈춘 동안은 세지 않고 다시 시작
            return
        if w["t0"] is None:
            w["t0"], w["p0"] = time.monotonic(), pos
            return
        wall = time.monotonic() - w["t0"]
        media = pos - w["p0"]
        speed = float(P.property("speed", 1.0) or 1.0)
        why = P.check_display_sync(media / max(0.1, speed), wall)
        if why:
            self._sync_timer.stop()
            self.settings.q.setValue("play/display_sync_bad", P.gl_renderer)   # 이 그래픽 카드는 다음부터 처음부터 끔
            self.statusBar().showMessage(f"화면 박자 맞춤을 이 컴퓨터에서는 쓰지 않습니다 ({why})", 8000)
        elif wall >= 8.0:
            self._sync_timer.stop()                       # 8초 동안 문제없으면 이 영상은 감시 끝

    def _set_hwdec_mode(self, mode: str) -> None:
        self.settings.hwdec_mode = mode
        self.player.set_hwdec_mode(mode)
        for m, a in self.a_hwdec.items():
            a.setChecked(m == mode)
        names = {"auto": "자동", "direct": "그래픽 카드 직접 연결", "dxva2": "예전 방식 (DXVA2)", "no": "CPU 로만"}
        self.notify(f"영상 풀기 방식: {names.get(mode, mode)} — 지금 영상에 바로 적용합니다")

    def _on_codec(self, codec: str) -> None:
        self._codec = codec
        self._update_info()

    def _update_info(self) -> None:
        w, h = self.player.video_size
        codec = self._codec.split(" ")[0].upper() if self._codec else ""
        hw = self._hwdec
        hw_txt = "소프트웨어 디코딩" if (not hw or hw == "no") else f"하드웨어 디코딩 ({hw})"
        parts = [p for p in (codec, f"{w}×{h}" if w else "", hw_txt if codec else "") if p]
        self.lbl_info.setText(" · ".join(parts))

    def _on_log(self, level: str, component: str, msg: str) -> None:
        if level in ("error", "fatal"):
            self.statusBar().showMessage(f"[{component}] {msg}", 8000)
        print(f"[mpv {level}] {component}: {msg}", file=sys.stderr)

    def _fill_recent(self) -> None:
        self.m_recent.clear()
        for r in self.settings.recent[:15]:
            a = QAction(r if len(r) < 90 else "…" + r[-88:], self)
            a.triggered.connect(lambda _c, t=r: self.open_target(t))
            self.m_recent.addAction(a)

    # ------------------------------------------------------------------ 다운로드
    def open_download_dialog(self) -> None:
        url = self.url_edit.text().strip()
        if not is_url(url):
            url = ""
        dlg = DownloadDialog(url, self.settings, self)
        ok = dlg.exec() == QDialog.DialogCode.Accepted
        req = dlg.request(self.ffmpeg, self.js_runtime) if ok else None
        dlg.deleteLater()   # 파이썬 함수가 끝날 때가 아니라 이벤트 루프에서 Qt 가 지우게
        if req is None:
            return
        req.pot_cli = self.pot_cli
        if not is_url(req.url):
            QMessageBox.warning(self, APP_NAME, "유튜브 링크를 입력하세요.")
            return
        self.library.set_extra_folders([req.out_dir])
        job = DownloadJob(req)
        self.downloads.add_job(job)
        self._show_dock(self.dock_downloads)

    def _change_download_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "다운로드 폴더", self.settings.download_dir)
        if d:
            self.settings.download_dir = d
            self.library.set_extra_folders([d])

    # ------------------------------------------------------------------ 360도
    def set_vr(self, on: bool, projection: str | None = None, stereo: str | None = None) -> None:
        if on and self._music_on:
            self.notify("음악·소리만 재생 중에는 360도 모드를 쓸 수 없습니다")
            on = False
        if on and projection is None and self._current_is_youtube and self.player.vr.projection == "equirect":
            projection = "eac"   # 유튜브 360도 영상은 EAC 큐브맵으로 온다
        self.player.set_vr_enabled(on, projection, stereo)
        on = self.player.vr_enabled
        self.controls.set_vr(on)
        self.a_vr.blockSignals(True)
        self.a_vr.setChecked(on)
        self.a_vr.blockSignals(False)
        for k, a in self.a_proj.items():
            a.setChecked(k == self.player.vr.projection)
        for k, a in self.a_stereo.items():
            a.setChecked(k == self.player.vr.stereo)
        self.lbl_vr.setText(self.player.vr.describe() if on else "")
        self._refresh_hud()
        if on:
            self.notify("360도 모드: 드래그로 둘러보고 휠로 확대합니다 (3 키로 끔)")
        elif self.sender() is not None or not self._current:
            pass

    def _set_projection(self, key: str) -> None:
        self.player.set_vr_enabled(self.player.vr_enabled, projection=key)
        self.lbl_vr.setText(self.player.vr.describe() if self.player.vr_enabled else "")

    def _set_fisheye(self, fov: float | None = None, swap: bool | None = None) -> None:
        if fov is not None:
            self.player.vr.fisheye_fov_deg = fov
        if swap is not None:
            self.player.vr.fisheye_swap = swap
        self.player.update()
        self.lbl_vr.setText(self.player.vr.describe() if self.player.vr_enabled else "")

    def _set_stereo(self, key: str) -> None:
        self.player.set_vr_enabled(self.player.vr_enabled, stereo=key)
        self.lbl_vr.setText(self.player.vr.describe() if self.player.vr_enabled else "")

    def _on_vr_changed(self, vr) -> None:
        if self.player.vr_enabled:
            self.lbl_vr.setText(vr.describe())
        self._refresh_hud()

    def _toggle_hq(self, on: bool) -> None:
        self.settings.vr_hq = on
        self.player.set_vr_options(hq=on)

    def _set_max_mag(self, v: float) -> None:
        self.settings.vr_max_magnification = v
        self.player.set_vr_options(max_magnification=v)

    def _toggle_sponsor(self, on: bool) -> None:
        self.skipper.enabled = on
        self.notify("협찬 구간 자동 건너뛰기 " + ("켬" if on else "끔"))

    def _set_stream_height(self, h: int) -> None:
        self.settings.stream_max_height = h
        self.player.mpv["ytdl-format"] = f"bestvideo[height<={h}]+bestaudio/best[height<={h}]/best"
        self.resolver.max_height = h

    # ------------------------------------------------------------------ 기타 동작
    def _set_volume(self, v: int) -> None:
        self.player.set_volume(v)
        self.settings.volume = v

    def _nudge_volume(self, delta: int) -> None:
        cur = float(self.player.property("volume", 100.0))
        self._set_volume(int(max(0, min(150, cur + delta))))

    def take_screenshot(self) -> None:
        if self._music_on:
            self.notify("음악·소리만 재생 중에는 화면 캡처를 할 수 없습니다")
            return
        if not self._current or self.player.video_size[0] == 0:
            self.notify("재생 중인 영상이 없어 캡처할 수 없습니다")
            return
        d = Path(self.settings.capture_dir)
        d.mkdir(parents=True, exist_ok=True)
        name = d / f"캡처_{_dt.datetime.now():%Y%m%d_%H%M%S}.png"
        if not self.player.screenshot(str(name)):       # 끝나면 _on_screenshot_done
            self._on_screenshot_done(str(name), False)

    def _on_screenshot_done(self, path: str, ok: bool) -> None:
        p = Path(path)
        note = ""
        if not ok:
            # 원본 해상도 캡처가 안 되면 창에 보이는 크기로라도 저장
            ok = self.player.screenshot_window(path)
            note = " (화면 크기)"
        if not ok:
            self.notify("캡처에 실패했습니다", 4000)
            return
        from PySide6.QtGui import QImageReader
        sz = QImageReader(path).size()
        res = f"{sz.width()}×{sz.height()}" if sz.isValid() else ""
        self.notify(f"캡처를 저장했습니다{note}: {p.name}" + (f" · {res}" if res else ""), 5000,
                    "폴더 열기", lambda: self._open_folder(p.parent))

    def _open_folder(self, d: Path) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def _change_capture_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "캡처 저장 폴더", self.settings.capture_dir)
        if d:
            self.settings.capture_dir = d
            self.notify(f"캡처 저장 폴더: {d}")

    def cycle_subtitles(self) -> None:
        tracks = [t for t in (self.player.property("track-list", []) or []) if t.get("type") == "sub"]
        if not tracks:
            self.notify("이 영상에는 자막이 없습니다")
            return
        self.player.cycle_subtitles()
        cur = self.player.property("sid", False)
        if cur in (False, None, "no"):
            self.notify("자막 끔")
        else:
            t = next((x for x in tracks if x.get("id") == cur), {})
            self.notify(f"자막: {t.get('title') or t.get('lang') or cur} ({tracks.index(t) + 1 if t in tracks else '?'}/{len(tracks)})")

    # ------------------------------------------------------------------ 음악 재생 화면
    def _apply_music_mode(self) -> None:
        """음악 파일이거나 '소리만 재생'이면 영상 자리에 음악 화면을 보이고, 캡처·360도 버튼을 끈다."""
        on = bool(self._current) and (self._media_audio or self._audio_only)
        changed = on != self._music_on
        self._music_on = on
        self.stage_stack.setCurrentIndex(1 if on else 0)
        self.controls.set_video_tools_enabled(not on)
        self.a_shot.setEnabled(not on)
        self.a_vr.setEnabled(not on)
        if on:
            if self.player.vr_enabled:
                self.set_vr(False)
            self._hide_hud_info()          # 영상 정보(코덱·해상도) 알약은 음악 화면에 필요 없다
            self._refresh_music_info()
            self.music.set_playing(not bool(self.player.property("pause", True)))
            self._load_cover()
        if changed:
            self._set_level_meter(on)

    def _refresh_music_info(self) -> None:
        md = {str(k).lower(): str(v) for k, v in (self.player.property("metadata", {}) or {}).items()}
        title = md.get("title") or self.lbl_title.text() or ""
        if not title and self._current:
            title = self._current if is_url(self._current) else Path(self._current).stem
        if title.startswith("유튜브 정보"):
            title = ""
        if self._current and not is_url(self._current) and title == Path(self._current).name:
            title = Path(self._current).stem     # 파일 이름이면 확장자는 빼고
        artist = " · ".join(x for x in (md.get("artist") or md.get("album_artist") or "", md.get("album", "")) if x)
        kind = "음악 재생" if self._media_audio else "소리만 재생"
        self.music.set_track(title, artist, kind)

    def _load_cover(self) -> None:
        """표지 그림: 음악 파일은 안에 든 그림(ffmpeg), 유튜브는 영상 썸네일."""
        target = self._current
        if not target or self._cover_for == target:
            return
        self._cover_for = target
        vid = youtube_video_id(target) if is_url(target) else None
        ffmpeg = self.ffmpeg

        def work() -> None:
            data = b""
            try:
                if vid:
                    import urllib.request
                    for q in ("maxresdefault", "hqdefault"):
                        try:
                            with bootstrap.https_open(urllib.request.Request(
                                    f"https://i.ytimg.com/vi/{vid}/{q}.jpg"), timeout=8) as r:
                                data = r.read()
                            if len(data) > 2000:
                                break
                        except Exception:  # noqa: BLE001
                            data = b""
                elif ffmpeg and not is_url(target):
                    data, _code = bootstrap.run_low_priority(
                        [ffmpeg, "-v", "error", "-i", target, "-map", "0:v:0", "-frames:v", "1",
                         "-vf", "scale='min(800,iw)':-2", "-f", "image2pipe", "-c:v", "mjpeg", "-"], timeout=20)
            except Exception:  # noqa: BLE001
                data = b""
            self._cover_sig.ready.emit(target, data or b"")

        threading.Thread(target=work, daemon=True).start()

    def _on_cover(self, target: str, data: bytes) -> None:
        if target != self._current:
            return
        pm = QPixmap()
        if data:
            pm.loadFromData(data)
        self.music.set_cover(pm if not pm.isNull() else None)

    def _set_level_meter(self, on: bool) -> None:
        """음악 화면 막대용 소리 크기 측정(astats). 음악 화면일 때만 켠다."""
        try:
            if on:
                self.player.mpv.command("af", "add", "@cpviz:lavfi=[astats=metadata=1:reset=1:"
                                                     "measure_perchannel=none:measure_overall=RMS_level]")
            else:
                self.player.mpv.command("af", "remove", "@cpviz")
        except Exception:  # noqa: BLE001
            pass

    def _audio_level_db(self) -> float | None:
        md = self.player.property("af-metadata/cpviz", None)
        if not md:
            return None
        v = md.get("lavfi.astats.Overall.RMS_level")
        try:
            return -90.0 if v in (None, "-inf") else float(v)
        except (TypeError, ValueError):
            return None

    def _on_audio_button(self, on: bool) -> None:
        if on == self._audio_only:
            return
        self.a_audio_only.setChecked(on)
        self.toggle_audio_only(on)

    def toggle_audio_only(self, on: bool) -> None:
        tracks = self.player.property("track-list", []) or []
        if on and tracks and not any(t.get("type") == "audio" for t in tracks):
            # 소리 없는 영상에서 영상을 끄면 mpv 가 재생할 것이 없어 멈춘다
            self.a_audio_only.setChecked(False)
            self.controls.set_audio_only(False)
            self.notify("이 영상에는 소리가 없어 '소리만 재생'을 쓸 수 없습니다", 4000)
            return
        self._audio_only = on
        self.controls.set_audio_only(on)
        if getattr(self, "edge", None):
            self.edge.set_audio_only(on)
        try:
            self.player.mpv["vid"] = "no" if (on or self._media_audio) else "auto"
        except Exception:  # noqa: BLE001
            pass
        self._apply_music_mode()
        self.notify("소리만 재생합니다 (영상 끔). 창을 최소화해도 계속 들립니다" if on else "영상을 다시 켰습니다")

    def _fill_audio_devices(self) -> None:
        self.m_audio.clear()
        devices = self.player.property("audio-device-list", []) or []
        cur = self.settings.audio_device
        g = QActionGroup(self)
        for d in devices:
            name = str(d.get("name", ""))
            desc = str(d.get("description", name))
            a = QAction(("자동 (시스템 기본)" if name == "auto" else desc), self)
            a.setCheckable(True)
            a.setChecked(name == cur)
            a.triggered.connect(lambda _c, n=name, ds=desc: self._set_audio_device(n, ds))
            g.addAction(a)
            self.m_audio.addAction(a)
        if not devices:
            self.m_audio.addAction("장치 목록을 가져올 수 없습니다").setEnabled(False)

    def _set_audio_device(self, name: str, desc: str) -> None:
        self.settings.audio_device = name
        try:
            self.player.mpv["audio-device"] = name
        except Exception as e:  # noqa: BLE001
            self.notify(f"소리 출력 장치를 바꾸지 못했습니다: {e}", 6000)
            return
        self.notify(f"소리 출력: {desc}")

    def register_default_player(self) -> None:
        if sys.platform == "win32":
            from classplayer.platform_win import register_default_player
            try:
                msg = register_default_player()
            except Exception as e:  # noqa: BLE001
                msg = f"등록에 실패했습니다: {e}"
            QMessageBox.information(self, "기본 플레이어로 등록", msg)
        else:
            QMessageBox.information(self, "기본 플레이어로 등록",
                                    "맥에서는 Finder에서 영상 파일을 선택하고 ⌘I(정보 가져오기) > '다음으로 열기'에서 "
                                    "ClassPlayer를 고른 뒤 '모두 변경…'을 누르세요. 그 확장자의 모든 파일이 ClassPlayer로 열립니다.")

    def _focus_search(self) -> None:
        self._show_dock(self.dock_library)
        self.library.focus_search()

    def _show_env(self) -> None:
        P = self.player
        hw = self._hwdec or "(재생 중이 아님)"
        lines = [
            f"ClassPlayer: {__version__} ({sys.platform})",
            f"yt-dlp: {self.ytdlp or '없음'}", f"ffmpeg: {self.ffmpeg or '없음'}", f"ffprobe: {self.ffprobe or '없음'}",
            f"JS 런타임: {self.js_runtime or '없음 (유튜브 일부 화질이 빠질 수 있음)'}",
            f"libmpv: {P.property('mpv-version', '')}",
            f"그래픽: {P.gl_renderer or '?'}",
            f"영상 풀기 방식: {P.hwdec_mode} → {P.property('hwdec', '')}",
            f"하드웨어 디코딩: {hw}",
        ]
        if self._current:
            vw, vh = P.video_size
            fps = P.property("container-fps", 0) or 0
            vbr = P.property("video-bitrate", 0) or 0
            lines += [
                f"지금 영상: {self._codec.split(' ')[0] if self._codec else '?'} {vw}×{vh} {fps:.2f}fps"
                + (f" {vbr / 1e6:.1f}Mbps" if vbr else ""),
                f"버린 프레임: {P.property('frame-drop-count', 0)} (디코더 {P.property('decoder-frame-drop-count', 0)}), "
                f"늦게 그린 프레임: {P.property('vo-delayed-frame-count', 0)}",
                f"하드웨어 디코딩 오류: {P.hwdec_errors}번",
                "화면 박자: " + (f"맞춤 (모니터 {P.property('display-fps', 0) or 0:.0f}Hz, 실제 교체 "
                                 f"{P.property('estimated-display-fps', 0) or 0:.1f}Hz, 흔들림 "
                                 f"{P.property('vsync-jitter', 0) or 0:.2f}, 박자 놓친 프레임 "
                                 f"{P.property('mistimed-frame-count', 0)})" if P.display_sync and not P.sync_fallback
                                 else f"영상 시계 ({P.sync_fallback or '설정에서 끔'})"),
                f"소리 출력: {P.property('current-ao', '') or '?'}",
            ]
            r = P.cloud.current if P.cloud else None
            if r is not None and not r.closed:
                st = r.stats
                lines.append(f"드라이브 읽기: 조각 {st['fetched']}개 {st['bytes'] / 1e6:.0f}MB, 다시 읽기 {st['retries']}번, "
                             f"기다림 {st['waits']}번 {st['wait_secs']:.1f}초, 앞서 받아 둠 {r.buffered_ahead / 1e6:.0f}MB"
                             + (f", 오류 {len(st['errors'])}" if st["errors"] else ""))
        txt = "\n".join(lines)
        box = QMessageBox(QMessageBox.Icon.Information, "환경 정보", txt, QMessageBox.StandardButton.Ok, self)
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        copy = box.addButton("복사", QMessageBox.ButtonRole.ActionRole)
        copy.setToolTip("이 내용을 복사해 오류 신고·문의에 붙여 넣을 수 있습니다")
        copy.clicked.connect(lambda: (QApplication.clipboard().setText(txt), self.notify("환경 정보를 복사했습니다")))
        box.exec()
        box.deleteLater()

    # ------------------------------------------------------------------ 전체화면
    def toggle_fullscreen(self) -> None:
        if not self._fullscreen:
            # 라이브러리·재생목록·다운로드 등 모든 도크를 숨기고 영상만 보이게 (떠 있는 도크 포함)
            self._dock_state = {d: d.isVisible() for d in self.findChildren(QDockWidget)}
            for d in self._dock_state:
                d.hide()
            self.side_rail.hide()
            self.url_bar.hide()
            self.banner.hide()
            self.menuBar().hide()
            self.statusBar().hide()
            self._set_controls_overlay(True)
            self.showFullScreen()
            self._fullscreen = True
            self.edge.set_suspended(True)      # 수업 화면(전체화면) 위에는 조작판을 띄우지 않는다
            self.controls.set_fullscreen(True)
            self._hide_timer.start()
        else:
            self._hide_timer.stop()
            self._set_controls_overlay(False)
            self.showNormal()
            self.controls.set_fullscreen(False)
            self.menuBar().show()
            self.statusBar().show()
            self.url_bar.show()
            self.controls.show()
            for d, vis in self._dock_state.items():
                d.setVisible(vis)
            self.side_rail.show()
            self._fullscreen = False
            QTimer.singleShot(0, self._update_rail)
            self.edge.set_suspended(False)
            self.player.setCursor(Qt.CursorShape.OpenHandCursor if self.player.vr_enabled else Qt.CursorShape.ArrowCursor)

    # ------------------------------------------------------------------ 창을 영상 비율에 맞추기
    def _on_video_size_for_fit(self, w: int, h: int) -> None:
        if not getattr(self, "_fit_pending", False) or not (w and h):
            return
        self._fit_pending = False
        if self.settings.fit_window:
            # 360 감지·음악 판정이 끝난 뒤에 맞춘다
            QTimer.singleShot(350, self.fit_window_to_video)

    def fit_window_to_video(self, user: bool = False, _again: bool = True) -> bool:
        """영상 비율을 그대로 두고(자르거나 늘이지 않음) 창 크기를 바꿔 위아래·양옆 검은 띠를 없앤다.

        영상 자리의 폭을 그대로 두고 높이를 맞추되, 화면을 넘으면 화면 안에서 가장 크게 줄인다(세로 영상 포함).
        전체화면·최대화·360도·음악 화면일 때는 하지 않는다.
        """
        vw, vh = self.player.video_size
        why = ""
        if not (vw and vh) or self._music_on:
            why = "맞출 영상이 없습니다"
        elif self.player.vr_enabled:
            why = "360도 영상은 보는 방향에 따라 화면이 바뀌어 맞추지 않습니다"
        elif self._fullscreen or self.isMaximized() or self.isFullScreen():
            why = "전체화면·최대화 중에는 창 크기를 바꿀 수 없습니다"
        if why:
            if user:
                self.notify(why, 3000)
            return False
        a = vw / vh
        sw, sh = self.stage.width(), self.stage.height()
        # 사용자가 정한 창 폭(마지막으로 손으로 바꾼 크기)에서 시작한다: 세로 영상 뒤에 가로 영상이 작아지지 않게
        base = getattr(self, "_fit_base_win_w", 0) or self.width()
        start_w = max(320, sw + base - self.width())
        scr = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        fg, g = self.frameGeometry(), self.geometry()
        frame_w, frame_h = fg.width() - g.width(), fg.height() - g.height()
        chrome_w, chrome_h = self.width() - sw, self.height() - sh
        max_sw = max(320, scr.width() - frame_w - chrome_w)
        max_sh = max(180, scr.height() - frame_h - chrome_h)
        new_sw, new_sh = min(start_w, max_sw), round(min(start_w, max_sw) / a)
        if new_sh > max_sh:
            new_sh = max_sh
            new_sw = round(new_sh * a)
        if new_sw > max_sw:
            new_sw = max_sw
            new_sh = round(new_sw / a)
        if new_sh < 200:               # 너무 납작해지지 않게
            new_sh = 200
            new_sw = min(max_sw, round(new_sh * a))
        if not getattr(self, "_fit_base_win_w", 0):
            self._fit_base_win_w = self.width()
        if abs(new_sw - sw) < 3 and abs(new_sh - sh) < 3:
            return True
        self._fitting = True
        self.resize(self.width() + new_sw - sw, self.height() + new_sh - sh)

        def settle() -> None:
            self._fitting = False
            if _again:   # 폭이 바뀌면 위아래 막대 높이도 바뀔 수 있어 한 번 더 맞춘다
                self.fit_window_to_video(_again=False)
        QTimer.singleShot(60, settle)
        # 화면 밖으로 나가면 안으로 들인다
        fg = self.frameGeometry()
        dx = min(0, scr.right() - fg.right()) or max(0, scr.left() - fg.left())
        dy = min(0, scr.bottom() - fg.bottom()) or max(0, scr.top() - fg.top())
        if dx or dy:
            self.move(self.x() + dx, self.y() + dy)
        return True

    # ------------------------------------------------------------------ 자동 받기
    def _make_auto_job(self, item) -> DownloadJob:
        s = self.settings
        req = DownloadRequest(url=item.url, out_dir=s.download_dir, preset=s.download_preset,
                              subtitles=s.download_subtitles, remove_sponsors=s.download_remove_sponsors,
                              ffmpeg_path=self.ffmpeg, js_runtime=self.js_runtime, pot_cli=self.pot_cli)
        job = DownloadJob(req)
        job.display = "[자동] " + item.label()
        self.downloads.add_job(job)       # 다운로드 창에 진행 표시 + 시작
        return job

    def _auto_wait_reason(self) -> str:
        """지금은 자동 받기를 쉬어야 하면 그 이유."""
        if self.settings.auto_pause_streaming and self._current and is_url(self._current) \
                and not bool(self.player.property("pause", True)):
            return "유튜브 재생 중 (멈추거나 끝나면 이어서 받습니다)"
        if any(j.is_running() for j in getattr(self, "_rec_jobs", [])):
            return "녹화·녹음 중"
        return ""

    def _set_autodl_enabled(self, on: bool) -> None:
        self.autodl_store.set_enabled(on)
        if not on:
            self.autodl.stop_current()
        else:
            self.autodl.run_now()

    def _queue_add(self, entries: list, source: str, playlist: str = "", replace_link: bool = False) -> int:
        n = self.autodl_store.add_many(entries, source=source, playlist=playlist, replace_link=replace_link)
        skipped = len(entries) - n
        if n:
            msg = f"받을 목록에 {n}개를 담았습니다" + (f" (이미 있는 {skipped}개 제외)" if skipped else "") + \
                  (" · 앱이 켜져 있는 동안 차례로 받습니다" if self.autodl_store.enabled else " · 자동 받기가 꺼져 있습니다")
            self.notify(msg, 5000, "목록 보기", lambda: self._show_dock(self.dock_autodl))
            self.autodl.run_now()
        else:
            self.notify("이미 받을 목록에 있는 영상입니다", 3000)
        return n

    def _queue_from_url_bar(self) -> None:
        url = self.url_edit.text().strip() or (self._current if is_url(self._current) else "")
        if not is_url(url):
            self.notify("입력칸에 유튜브 링크를 넣고 다시 누르세요", 3500)
            return
        if is_playlist_url(url) and not youtube_video_id(url):
            self._add_playlist_source(url)
            return
        title = self.lbl_title.text() if url == self._current else ""
        self._queue_add([(url, title)], "링크")

    def _queue_link_dialog(self) -> None:
        from PySide6.QtWidgets import QInputDialog
        clip = QApplication.clipboard().text().strip()
        url, ok = QInputDialog.getText(self, "받을 목록에 담기", "유튜브 영상 링크 (재생목록 링크면 '가져올 곳'에 추가합니다)",
                                       text=clip if is_url(clip) else "")
        url = url.strip()
        if not ok or not url:
            return
        if is_playlist_url(url) and not youtube_video_id(url):
            self._add_playlist_source(url)
        elif is_url(url):
            self._queue_add([(url, "")], "링크")

    def _queue_playlist_links(self, name: str) -> None:
        links = self.playlists.links(name)
        if links:
            self._queue_add(links, name, playlist=name, replace_link=True)

    def _add_playlist_source(self, url: str = "") -> None:
        from PySide6.QtWidgets import QInputDialog
        if not url:
            clip = QApplication.clipboard().text().strip()
            url, ok = QInputDialog.getText(self, "유튜브 재생목록 가져오기",
                                           "재생목록 링크 (공개 또는 일부 공개) — 새 영상이 생길 때마다 받습니다",
                                           text=clip if is_playlist_url(clip) else "")
            if not ok:
                return
        url = url.strip()
        if not is_playlist_url(url):
            QMessageBox.warning(self, APP_NAME, "유튜브 재생목록 링크(…list=…)를 넣어 주세요.")
            return
        src = self.autodl_store.add_source(Source(kind="playlist", url=playlist_url(url), name="재생목록 확인 중…"))
        self._fetch_first(src)

    def _add_liked_source(self) -> None:
        dlg = LikedDialog(self)
        ok = dlg.exec() == QDialog.DialogCode.Accepted
        kind, browser, pl = dlg.values()
        dlg.deleteLater()
        if not ok:
            return
        url = LIKED_URL if kind == "liked" else WATCH_LATER_URL
        name = "좋아요 표시한 동영상" if kind == "liked" else "나중에 볼 동영상"
        src = self.autodl_store.add_source(Source(kind=kind, url=url, name=name, browser=browser, playlist=pl))
        self._fetch_first(src)

    def _fetch_first(self, src: Source) -> None:
        self._first_sources.add(id(src))
        self._show_dock(self.dock_autodl)
        self.autodl_panel.set_status(f"목록을 가져오는 중… — {src.describe()}")
        self.autodl.fetch(src, first=True)

    def _on_source_fetched(self, src: Source, title: str, entries, err: str) -> None:
        if id(src) not in self._first_sources:
            return
        self._first_sources.discard(id(src))
        if err:
            self.autodl_store.remove_source(src)
            QMessageBox.warning(self, APP_NAME, f"목록을 가져오지 못했습니다.\n\n{err}")
            return
        if src.kind == "playlist":
            src.name = title or "유튜브 재생목록"
            if not src.playlist:
                src.playlist = self.playlists.unique_name(src.name) if not self.playlists.get(src.name) else src.name
        n = len(entries)
        box = QMessageBox(self)
        box.setWindowTitle("자동 받기")
        box.setText(f"‘{src.name}’에 영상이 {n}개 있습니다. 어떻게 할까요?")
        box.setInformativeText("앞으로 새로 추가되는 영상은 자동으로 확인해서 받습니다 (앱이 켜져 있을 때).")
        b_all = box.addButton(f"지금 있는 {n}개 모두 받기", QMessageBox.ButtonRole.AcceptRole)
        b_some = box.addButton("최근 10개만 받기" if src.kind != "playlist" else "앞의 10개만 받기",
                               QMessageBox.ButtonRole.AcceptRole) if n > 10 else None
        box.addButton("새로 추가되는 것만", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(b_all if n <= 30 else (b_some or b_all))
        box.exec()
        clicked = box.clickedButton()
        src.seen = [vid for vid, _u, _t in entries]
        src.last_check = time.time()
        chosen = entries if clicked is b_all else (entries[:10] if clicked is b_some else [])
        self.autodl_store.touch()
        if src.playlist and not self.playlists.get(src.playlist):
            src.playlist = self.playlists.create(src.playlist)
            self.autodl_store.touch()
        if chosen:
            self._queue_add([(u, t) for _v, u, t in chosen], src.name, playlist=src.playlist)
        else:
            self.notify(f"‘{src.name}’을(를) 가져올 곳에 추가했습니다. 새 영상이 생기면 받습니다", 5000)

    def _on_auto_item_finished(self, item) -> None:
        if item.status != "done" or not item.path:
            if item.status == "failed":
                self.statusBar().showMessage(f"자동 받기 실패: {item.label()} — {item.error}", 8000)
            return
        self.library.rescan()
        if item.playlist:
            if not self.playlists.get(item.playlist):
                self.playlists.create(item.playlist)
            replaced = self.playlists.replace_link(item.playlist, item.url, item.path) if item.replace_link else 0
            if not replaced and not self.playlists.has_target(item.playlist, item.path):
                self.playlists.add(item.playlist, item.path, item.title)
        c = self.autodl_store.counts()
        self.statusBar().showMessage(f"자동 받기 완료: {item.label()} · 남은 영상 {c['wait']}개", 6000)

    TAB_TIPS = {
        "라이브러리": "내 폴더의 영상·음악 목록 — 폴더 추가, 검색, 360°·미리 받기·녹화 골라 보기",
        "재생목록": "수업 순서대로 영상을 모아 두고 차례로 재생",
        "자동 받기": "담아 둔 유튜브 영상을 앱이 켜져 있는 동안 하나씩 차례로 받기",
        "다운로드": "받는 중인 영상·녹화의 진행 상황",
    }

    def _apply_tab_tips(self) -> None:
        """옆 창이 탭으로 묶이면 Qt 가 탭 막대를 새로 만들어서, 그때마다 설명을 다시 단다."""
        from PySide6.QtWidgets import QTabBar
        kind = self._source_text()[0] if hasattr(self, "_source") else ""
        dot_tab = {"playlist": "재생목록", "library": "라이브러리"}.get(kind, "")
        for tb in self.findChildren(QTabBar):
            for i in range(tb.count()):
                text = tb.tabText(i)
                tip = self.TAB_TIPS.get(text)
                if tip and tb.tabToolTip(i) != tip:
                    tb.setTabToolTip(i, tip)
                if text in ("재생목록", "라이브러리"):
                    # 재생 중인 출처 탭 옆 점 (다른 탭을 보고 있어도 어디서 재생 중인지)
                    tb.setTabIcon(i, _dot_icon("#f59e0b" if kind == "playlist" else "#60a5fa") if text == dot_tab
                                  else QIcon())

    def _localize_tooltips(self) -> None:
        if sys.platform == "darwin":
            return
        for w in self.findChildren(QWidget):
            t = w.toolTip()
            if t and ("⌘" in t or "⇧" in t):
                w.setToolTip(bootstrap.keys(t))

    def _show_dock(self, dock: QDockWidget) -> None:
        """도크를 보이게 한다. 전체화면 중이면 지금은 숨긴 채로 두고 전체화면을 끝낼 때 보이게 한다."""
        QTimer.singleShot(0, self._apply_tab_tips)
        for key, d in getattr(self, "_left_docks", {}).items():
            if d is dock:                       # 왼쪽 창은 옆 막대로 하나씩
                self.show_side(key)
                return
        if self._fullscreen:
            self._dock_state[dock] = True
            return
        dock.show()
        dock.raise_()

    def _set_controls_overlay(self, on: bool) -> None:
        """전체화면용 컨트롤바 모양 전환.

        맥에서 OpenGL 영상 위젯 위에 자식 위젯을 겹쳐 올리면 글자·색이 흐릿하게 합성되는 문제가 있어
        (배속 글자가 안 보임), 전체화면에서도 영상 아래 어두운 띠로 두고 자동 숨김 때만 사라지게 한다.
        CLASSPLAYER_FS_OVERLAY=1 이면 예전처럼 영상 위에 겹친다.
        """
        c = self.controls
        c.setProperty("overlay", on)
        if os.environ.get("CLASSPLAYER_FS_OVERLAY") == "1":
            if on:
                self._central_layout.removeWidget(c)
                c.setParent(self.stage)
            else:
                c.setParent(self.centralWidget())
                self._central_layout.addWidget(c)
        c.style().unpolish(c)
        c.style().polish(c)
        c.show()
        if on:
            c.raise_()
            self._place_overlay()

    def _place_overlay(self) -> None:
        if self.controls.parent() is self.stage:
            w = min(self.stage.width() - 40, 1100)
            h = self.controls.sizeHint().height()
            self.controls.setGeometry((self.stage.width() - w) // 2, self.stage.height() - h - 24, w, h)

    def _auto_hide_controls(self) -> None:
        if self._fullscreen and not self.controls.slider.isSliderDown() and not self.controls.underMouse() \
                and QApplication.activePopupWidget() is None:
            self.controls.hide()
            self.preview.hide()
            self.player.setCursor(Qt.CursorShape.BlankCursor)

    def _on_mouse_moved(self) -> None:
        if self._fullscreen:
            if not self.controls.isVisible():
                self.controls.show()
            self.player.setCursor(Qt.CursorShape.OpenHandCursor if self.player.vr_enabled else Qt.CursorShape.ArrowCursor)
            self._hide_timer.start()

    # ------------------------------------------------------------------ 단축키 (전역, 입력창 제외)
    def eventFilter(self, obj: QObject, e: QEvent) -> bool:
        if obj is getattr(self, "stage", None) and e.type() in (QEvent.Type.Resize, QEvent.Type.Move):
            self._place_overlay()
            if self.loading.isVisible():
                self.loading.move((self.stage.width() - self.loading.width()) // 2,
                                  (self.stage.height() - self.loading.height()) // 2)
            if self.toast.isVisible():
                self.toast.move((self.stage.width() - self.toast.width()) // 2, 24)
            self._refresh_hud()
            return False
        if e.type() == QEvent.Type.KeyPress and QApplication.activeWindow() is self:
            fw = QApplication.focusWidget()
            if isinstance(fw, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)) or \
                    (isinstance(fw, QComboBox) and fw.isEditable()):
                if e.key() == Qt.Key.Key_Escape and fw is self.url_edit:
                    if self.search_panel.isVisible():
                        self.search_panel.close_panel()
                    self.player.setFocus()
                    return True
                if e.key() == Qt.Key.Key_Down and fw is self.url_edit and self.search_panel.isVisible():
                    self.search_panel.list.setFocus()
                    return True
                return False
            if self._handle_key(e):
                return True
        return super().eventFilter(obj, e)

    def _handle_key(self, e) -> bool:
        k, mods = e.key(), e.modifiers()
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier | Qt.KeyboardModifier.AltModifier):
            return False
        p = self.player
        K = Qt.Key
        if k in (K.Key_Space, K.Key_K):
            p.toggle_pause()
        elif k == K.Key_Left:
            p.seek_relative(-60 if shift else -10)
        elif k == K.Key_Right:
            p.seek_relative(60 if shift else 10)
        elif k == K.Key_J:
            p.seek_relative(-10)
        elif k == K.Key_L:
            p.seek_relative(10)
        elif k == K.Key_Up:
            self._nudge_volume(5)
        elif k == K.Key_Down:
            self._nudge_volume(-5)
        elif k == K.Key_M:
            p.toggle_mute()
        elif k == K.Key_F:
            self.toggle_fullscreen()
        elif k == K.Key_Escape:
            if self._fullscreen:
                self.toggle_fullscreen()
            else:
                return False
        elif k == K.Key_3 or k == K.Key_V:
            self.set_vr(not p.vr_enabled)
        elif k == K.Key_R:
            p.vr_reset()
        elif k == K.Key_N:
            self.play_next()
        elif k == K.Key_P:
            self.play_prev()
        elif k == K.Key_I:
            self._mark_now(True)
        elif k == K.Key_O:
            self._mark_now(False)
        elif k == K.Key_S:
            p.cycle_subtitles()
        elif k == K.Key_A:
            p.cycle_audio()
        elif k == K.Key_BracketLeft:
            self._change_speed(-0.25)
        elif k == K.Key_BracketRight:
            self._change_speed(0.25)
        elif k == K.Key_Comma:
            p.frame_step(back=True)
        elif k == K.Key_Period:
            p.frame_step()
        elif k == K.Key_Plus or k == K.Key_Equal:
            if p.vr_enabled:
                p.vr_zoom(0.85)
        elif k == K.Key_Minus:
            if p.vr_enabled:
                p.vr_zoom(1.0 / 0.85)
        else:
            return False
        return True

    def _change_speed(self, delta: float) -> None:
        cur = float(self.player.property("speed", 1.0))
        new = max(0.25, min(4.0, round((cur + delta) * 4) / 4))
        self.player.set_speed(new)
        self.controls.set_speed(new)
        self.notify(f"재생 속도 {new:g}×", 1500)

    # ------------------------------------------------------------------ 드래그 앤 드롭 / 종료
    def dragEnterEvent(self, e: QDragEnterEvent) -> None:
        if e.mimeData().hasUrls() or e.mimeData().hasText():
            e.acceptProposedAction()

    def dropEvent(self, e: QDropEvent) -> None:
        md = e.mimeData()
        if md.hasUrls():
            for u in md.urls():
                target = u.toLocalFile() if u.isLocalFile() else u.toString()
                if target:
                    self.open_target(target)
                    break
        elif md.hasText():
            self.open_target(md.text())

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        if hasattr(self, "search_panel"):
            self._place_search_panel()
        # 사용자가 손으로 바꾼 창 폭을 기억 (창 맞추기가 바꾼 것·전체화면·최대화는 제외)
        if not getattr(self, "_fitting", False) and not self._fullscreen and not self.isMaximized() \
                and not self.isFullScreen() and self.isVisible():
            self._fit_base_win_w = self.width()

    def closeEvent(self, e: QCloseEvent) -> None:
        self.edge.close_all()
        if self._explorer is not None:
            self._explorer.quit_hidden()     # 숨어 있는 탐색기는 함께 끝냄 (보이는 탐색기는 그대로)
        self.autodl.shutdown()
        self.downloads.cancel_all()
        self.settings.library_folders = self.library.folders
        self.player.shutdown()
        super().closeEvent(e)


_instance_name = ipc.instance_name
_send_to_running = ipc.send_to_running


def _listen_for_others(win: "MainWindow"):
    """나중에 띄워진 ClassPlayer 가 넘겨주는 파일을 받아 이 창에서 연다."""
    import json
    from PySide6.QtNetwork import QLocalServer
    name = _instance_name()
    server = QLocalServer(win)
    QLocalServer.removeServer(name)          # 예전에 비정상 종료로 남은 통로 정리 (켜진 앱이 없을 때만 여기 온다)
    if not server.listen(name):
        return None
    bufs: dict = {}

    def on_conn() -> None:
        c = server.nextPendingConnection()
        if c is None:
            return
        bufs[c] = b""

        def on_read() -> None:
            bufs[c] = bufs.get(c, b"") + bytes(c.readAll())
            if b"\n" not in bufs[c]:
                return
            line = bufs.pop(c).split(b"\n", 1)[0]
            try:
                msg = json.loads(line.decode("utf-8"))
            except Exception:  # noqa: BLE001
                msg = {}
            paths = msg.get("open") or []
            renamed = msg.get("renamed")
            if isinstance(renamed, list) and len(renamed) == 2:
                win.on_file_renamed(str(renamed[0]), str(renamed[1]))     # 통영상 탐색기에서 이름을 바꿈
            elif paths:
                win.open_external(paths[0])
            else:
                win.showNormal() if win.isMinimized() else None
                win.raise_()
                win.activateWindow()
            c.disconnectFromServer()

        c.readyRead.connect(on_read)
        c.disconnected.connect(c.deleteLater)

    server.newConnection.connect(on_conn)
    return server


class _FileOpenFilter(QObject):
    """맥 Finder '다음으로 열기'·파일 더블클릭은 실행 인자가 아니라 열기 이벤트로 온다."""

    def __init__(self, win: "MainWindow") -> None:
        super().__init__(win)
        self.win = win

    def eventFilter(self, obj, ev) -> bool:  # noqa: N802
        if ev.type() == QEvent.Type.FileOpen:
            path = ev.file() or ev.url().toLocalFile()
            if path:
                QTimer.singleShot(0, lambda p=path: self.win.open_external(p))
            return True
        return False


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "--explorer":      # `classplayer --explorer` (개발 실행 진입점)
        from classplayer.explorer.app import main as explorer_main
        sys.exit(explorer_main(sys.argv[1:]))
    bootstrap.setup_library_paths()
    bootstrap.trust_os_certificates()
    fmt = QSurfaceFormat()
    fmt.setVersion(3, 3)
    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    fmt.setSwapInterval(1)
    QSurfaceFormat.setDefaultFormat(fmt)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("ClassPlayer")
    MainThreadGC(app)   # 작업 스레드에서 GC 가 돌다 Qt 객체 파괴와 겹쳐 죽는 것 방지
    app.setStyle("Fusion")   # 맥/윈도우에서 같은 모양으로 그리기
    apply_palette(app)
    app.setStyleSheet(QSS)
    args = [a for a in sys.argv[1:] if not a.startswith("-psn_")]   # macOS 가 붙이는 프로세스 인자 제외
    # 시험 중엔 앱 하나만 띄우기를 끈다 (CLASSPLAYER_INSTANCE_TEST=1 이면 그것도 시험)
    testing = bool(os.environ.get("CLASSPLAYER_SELFTEST") or (os.environ.get("CLASSPLAYER_TEST_SETTINGS")
                                                               and not os.environ.get("CLASSPLAYER_INSTANCE_TEST")))
    if not testing and _send_to_running([os.path.abspath(a) if not is_url(a) else a for a in args]):
        sys.exit(0)                          # 이미 켜진 창에서 연다
    icon_path = (bootstrap.bundled_dir() or Path(__file__).resolve().parent) / "assets" / "icon.png"
    if icon_path.exists():
        from PySide6.QtGui import QIcon
        app.setWindowIcon(QIcon(str(icon_path)))
    win = MainWindow()
    if args:
        win.collapse_side(remember=False)    # 파일로 열면 옆 창은 접은 채로 영상만
    if not testing:
        win._instance_server = _listen_for_others(win)
    app.installEventFilter(_FileOpenFilter(win))
    win.show()
    # 처음 실행(또는 안내 내용이 바뀐 뒤 첫 실행)에는 이용 안내를 확인받는다. 거절하면 끝낸다.
    st = win.settings
    if int(st.q.value("notice/accepted", 0) or 0) < NOTICE_VERSION and not os.environ.get("CLASSPLAYER_SELFTEST") \
            and not os.environ.get("CLASSPLAYER_SKIP_NOTICE"):
        if NoticeDialog(win, first_run=True).exec() != QDialog.DialogCode.Accepted:
            win.close()
            sys.exit(0)
        st.q.setValue("notice/accepted", NOTICE_VERSION)
        st.q.sync()
    if sys.platform.startswith("win") and bootstrap.bundled_dir():
        # 지난 업데이트 때 잠겨 있어 비켜 둔 옛 파일(*.cpold) 지우기
        from classplayer.update_apply import cleanup_old_files
        threading.Thread(target=cleanup_old_files, args=(Path(sys.executable).resolve().parent,), daemon=True).start()
    if args:
        # 창이 처음 그려진 뒤에 연다 (영상 출력 준비 전에 열면 libmpv 가 영상을 포기할 수 있다)
        QTimer.singleShot(0, lambda: win.open_external(args[0]))
    selftest = os.environ.get("CLASSPLAYER_SELFTEST")
    if selftest:
        _run_selftest(app, win, selftest)
    sys.exit(app.exec())


def _run_selftest(app: QApplication, win: "MainWindow", target: str) -> None:
    """패키징 검증용: 파일을 열고 6초 뒤 상태를 JSON 으로 출력하고 종료한다."""
    import json

    if target != "argv":
        win.open_target(target)

    def report() -> None:
        p = win.player
        info = {k: p.property(k) for k in ("hwdec-current", "video-codec", "video-params/w", "video-params/h",
                                              "time-pos", "frame-drop-count", "mpv-version")}
        info["ffmpeg"] = win.ffmpeg
        info["ffprobe"] = win.ffprobe
        info["js_runtime"] = win.js_runtime
        info["bundled"] = bool(bootstrap.bundled_dir())
        info["libmpv"] = bootstrap.loaded_libmpv_path()
        info["pot_cli"] = win.pot_cli
        info["vr"] = {"on": p.vr_enabled, "projection": p.vr.projection, "dual_stream": p.dual_stream,
                      "camera": win._stitch_cam.label if win._stitch_cam else None,
                      "fov": round((p.vr.stitch.fov_front + p.vr.stitch.fov_back) / 2, 2)}
        import urllib.request
        try:
            urllib.request.urlopen("https://api.github.com/", timeout=10)
            info["https_plain"] = "ok"
        except Exception as e:  # noqa: BLE001
            info["https_plain"] = f"error: {str(e)[:80]}"
        info["ssl"] = type(bootstrap.ssl_context()).__module__
        try:
            from classplayer.updater import fetch_latest
            info["https_app"] = "ok " + fetch_latest().version
        except Exception as e:  # noqa: BLE001
            info["https_app"] = f"error: {str(e)[:80]}"
        try:
            import curl_cffi  # noqa: F401
            info["curl_cffi"] = True
        except Exception as e:  # noqa: BLE001
            info["curl_cffi"] = f"error: {e}"
        try:
            from yt_dlp.downloader.external import FFmpegFD
            info["ytdlp_ffmpeg"] = bool(FFmpegFD.available())
        except Exception as e:  # noqa: BLE001
            info["ytdlp_ffmpeg"] = f"error: {e}"
        info_ok = (info.get("time-pos") or 0) > 2

        # 드라이브 방식(cpcloud://, 앱 조각 받기)으로도 같은 파일이 열리는지 — 윈도우 libmpv 의 스트림 콜백 확인
        info["sync"] = {"video-sync": p.property("video-sync"), "display-fps": p.property("display-fps"),
                        "estimated": p.property("estimated-display-fps"), "jitter": p.property("vsync-jitter"),
                        "fallback": p.sync_fallback, "on": p.display_sync, "gl": p.gl_renderer}
        info["current"] = win._current
        # 소리가 실제로 나오는지 (2026-12-19 '유튜브 소리 안 나옴' 신고 대응)
        info["audio"] = {"codec": p.property("audio-codec-name"), "aid": p.property("aid"),
                         "rate": p.property("audio-params/samplerate"),
                         "channels": p.property("audio-params/channel-count"),
                         "ao": p.property("current-ao"), "mute": p.property("mute"),
                         "volume": p.property("volume"),
                         "tracks": [f"{t.get('id')}:{t.get('codec')}{'*' if t.get('selected') else ''}"
                                    for t in (p.property("track-list") or []) if t.get("type") == "audio"]}
        info["side_collapsed"] = not any(d.isVisible() for d in win._left_docks.values())
        src = win._current if target == "argv" else target
        if not src or is_url(src) or not p.cloud:
            info["cloud"] = "건너뜀"
            finish(info, info_ok)
            return
        p.play(src, cloud=True)

        def cloud_report() -> None:
            r = p.cloud.current if p.cloud else None
            pos = p.property("time-pos", 0) or 0
            info["cloud"] = {"time-pos": pos, "w": p.property("video-params/w"),
                             "fetched": r.stats["fetched"] if r else None, "errors": r.stats["errors"][:3] if r else None}
            finish(info, info_ok and pos > 1)
        QTimer.singleShot(5000, cloud_report)

    def finish(info: dict, ok: bool) -> None:
        # 윈도우 묶음 앱의 표준 출력은 cp1252 일 수 있어 한글 경로가 섞이면 print 가 실패한다 → \uXXXX 로
        print("SELFTEST " + json.dumps(info, ensure_ascii=True, default=str), flush=True)
        win.close()
        app.exit(0 if ok else 1)

    QTimer.singleShot(int(float(os.environ.get("CLASSPLAYER_SELFTEST_WAIT", "6")) * 1000), report)


if __name__ == "__main__":
    main()
