"""'받기' 창: 유튜브 영상을 파일로 받는 일을 한곳에 모은다 (예전의 미리 받기 · 자동 받기 · 다운로드 창).

위에서부터  링크 넣고 [받기]  →  지금 받는 중(받기·녹화·녹음 진행) · 기다리는 영상 · 받지 못한 영상 · 다 받은 영상
→  새 영상 알아서 받기(유튜브 재생목록·좋아요 연결).
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QMenu, QPlainTextEdit, QPushButton, QRadioButton,
                               QVBoxLayout)

from classplayer.library.autodownload import AutoDownloadStore, QueueItem, Source, browser_choices
from classplayer.library.library import clean_title, short_path
from classplayer.settings import Settings
from classplayer.ui import icons
from classplayer.ui.side import Action, Row, RowList, SidePanel, icon_button, section
from classplayer.ui.thumbs import ThumbService
from classplayer.youtube.download import PRESET_BY_KEY, PRESETS

RED, GREEN = "#f87171", "#4ade80"


def ago(ts: float) -> str:
    if not ts:
        return "아직 확인 안 함"
    d = int(time.time() - ts)
    if d < 60:
        return "방금 확인"
    if d < 3600:
        return f"{d // 60}분 전 확인"
    if d < 86400:
        return f"{d // 3600}시간 전 확인"
    return f"{d // 86400}일 전 확인"


class LikedDialog(QDialog):
    """좋아요·나중에 볼 동영상 가져오기: 목록 종류, 브라우저, 넣을 재생목록."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("유튜브 좋아요 · 나중에 볼 동영상 가져오기")
        self.setMinimumWidth(520)
        self.r_liked = QRadioButton("좋아요 표시한 동영상")
        self.r_later = QRadioButton("나중에 볼 동영상")
        self.r_liked.setChecked(True)
        kind = QHBoxLayout()
        kind.addWidget(self.r_liked)
        kind.addWidget(self.r_later)
        kind.addStretch(1)
        self.browser = QComboBox()
        for key, label in browser_choices():
            self.browser.addItem(label, key)
        self.playlist = QLineEdit("유튜브 좋아요")
        self.r_liked.toggled.connect(lambda on: self.playlist.setText("유튜브 좋아요" if on else "나중에 볼 동영상"))
        form = QFormLayout()
        form.addRow("목록", kind)
        form.addRow("로그인한 브라우저", self.browser)
        form.addRow("넣을 재생목록", self.playlist)
        note = QLabel("유튜브에 로그인해 둔 브라우저를 고르세요. 로그인 정보는 목록을 가져오는 순간에만 그 브라우저에서 읽고, "
                      "ClassPlayer 에는 저장하지 않습니다.<br>· 맥: 처음에 '키체인' 허용 창이 뜨면 비밀번호를 넣고 '허용'을 누르세요."
                      "<br>· 윈도우: 최신 크롬·엣지는 보안 정책상 읽을 수 없어 파이어폭스(또는 웨일)를 권합니다."
                      "<br>· 안 되면 좋아요한 영상을 내 재생목록(일부 공개)에 담고 '유튜브 재생목록 링크'로 연결하세요.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("가져오기")
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText("취소")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)
        lay.addLayout(form)
        lay.addWidget(note)
        lay.addWidget(bb)

    def values(self) -> tuple[str, str, str]:
        return ("liked" if self.r_liked.isChecked() else "watchlater", str(self.browser.currentData()),
                self.playlist.text().strip())


class GetSettingsDialog(QDialog):
    """받기 설정: 화질·자막·저장 폴더. 한 번 정해 두면 모든 받기에 쓴다."""

    def __init__(self, settings: Settings, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("받기 설정")
        self.setMinimumWidth(520)
        self.settings = settings
        self.preset = QComboBox()
        for p in PRESETS:
            self.preset.addItem(p.label, p.key)
        self.preset.setCurrentIndex(max(0, self.preset.findData(settings.download_preset)))
        self.preset.setToolTip("받을 화질과 파일 형식")
        self.subs = QCheckBox("자막 함께 저장 (한국어, 영어, 자동 생성 포함)")
        self.subs.setChecked(settings.download_subtitles)
        self.subs.setToolTip("영상 옆에 자막 파일(srt)을 함께 저장합니다")
        self.sponsor = QCheckBox("협찬/자체 홍보 구간 잘라내기 (SponsorBlock)")
        self.sponsor.setChecked(settings.download_remove_sponsors)
        self.sponsor.setToolTip("다른 사용자가 표시해 둔 협찬·홍보 구간을 빼고 저장합니다")
        self.folder = QLineEdit(settings.download_dir)
        self.folder.setToolTip("받은 영상과 녹화·녹음을 저장할 폴더")
        browse = QPushButton("찾아보기…")
        browse.setToolTip("저장할 폴더 고르기")
        browse.clicked.connect(self._browse)
        fl = QHBoxLayout()
        fl.addWidget(self.folder, 1)
        fl.addWidget(browse)
        form = QFormLayout()
        form.addRow("화질/형식", self.preset)
        form.addRow("", self.subs)
        form.addRow("", self.sponsor)
        form.addRow("저장 폴더", fl)
        note = QLabel("1080p MP4는 어떤 기기에서도 열립니다. 360도 영상이나 4K 이상이 필요하면 '최고 화질'을 고르세요.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("저장")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("취소")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(note)
        lay.addWidget(buttons)

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "저장 폴더", self.folder.text())
        if d:
            self.folder.setText(d)

    def apply(self) -> None:
        s = self.settings
        s.download_preset = self.preset.currentData()
        s.download_subtitles = self.subs.isChecked()
        s.download_remove_sponsors = self.sponsor.isChecked()
        if self.folder.text().strip():
            s.download_dir = self.folder.text().strip()


def settings_summary(s: Settings) -> str:
    """받기 설정 한 줄: '1080p MP4 · 자막 포함 · ~/Movies/ClassPlayer 에 저장'."""
    label = PRESET_BY_KEY.get(s.download_preset, PRESETS[0]).label.split(" (")[0]
    subs = "자막 포함 · " if s.download_subtitles and s.download_preset != "audio" else ""
    return f"{label} · {subs}{short_path(s.download_dir)} 에 저장"


class JobRow(QObject):
    """진행 중이거나 끝난 받기·녹화 하나. 작업 스레드의 신호를 여기(메인 스레드)에서 받는다."""

    updated = Signal(object)
    ended = Signal(object)

    def __init__(self, job, item: QueueItem | None = None, retry: Callable[[], None] | None = None, parent=None) -> None:
        super().__init__(parent)
        self.job, self.item, self.retry = job, item, retry
        self.title = getattr(job, "display", "") or job.req.url
        self.kind = "녹음" if "녹음" in self.title else ("녹화" if "녹화" in self.title else "받기")
        self.state = "running"             # running | done | failed | canceled
        self.path = self.error = self.text = ""
        self.frac = -1.0
        self.t0 = time.monotonic()
        self._last = 0.0
        job.title_known.connect(self._on_title)
        job.progress.connect(self._on_progress)
        job.failed.connect(self._on_failed)
        job.finished.connect(self._on_finished)

    def target(self) -> str:
        """썸네일을 가져올 곳: 다 받은 파일, 녹화하는 원본 파일, 유튜브 링크."""
        rec = getattr(self.job, "rec", None)
        return self.path or (rec.src if rec is not None else self.job.req.url)

    def _on_title(self, title: str) -> None:
        if self.item is None or not self.item.title:
            self.title = title
        self.updated.emit(self)

    def _on_progress(self, frac: float, text: str) -> None:
        self.frac = frac if frac > 0.001 else self.frac
        self.text = re.sub(r"^받는 중 \d+% ?", "", text)
        now = time.monotonic()
        if now - self._last > 0.2:             # 진행 알림이 초당 수십 번 와도 화면은 조금만 다시 그린다
            self._last = now
            self.updated.emit(self)

    def _on_failed(self, msg: str) -> None:
        self.error = msg

    def _on_finished(self, path: str) -> None:
        self.path = path
        self.state = "done" if path else ("canceled" if self.error == "취소됨" else "failed")
        self.ended.emit(self)

    def row(self, thumbs: ThumbService) -> Row:
        t = self.target()
        thumb = lambda: thumbs.pixmap(t)       # noqa: E731
        if self.state == "running":
            sec = int(time.monotonic() - self.t0)
            text = self.text or ("시작하는 중" if self.kind == "받기" else f"{self.kind} 중")
            if self.frac < 0:                  # 얼마나 남았는지 모를 때만 걸린 시간을 보인다
                text += f" · {sec // 60}:{sec % 60:02d}"
            return Row(self.title, text, thumb=thumb, progress=self.frac,
                       right=f"{self.frac * 100:.0f}%" if self.frac >= 0 else "", payload=self,
                       actions=(Action("cancel", "close", "취소"),))
        if self.state == "done":
            return Row(clean_title(Path(self.path).name), f"{self.kind} 완료", thumb=thumb, sub_color=GREEN, payload=self,
                       actions=(Action("reveal", "folder", "저장한 파일을 폴더에서 보기"), Action("play", "play", "재생")))
        acts = (Action("retry", "refresh", "다시 받기"),) if self.retry else ()
        return Row(self.title, "실패: " + (self.error or "받지 못했습니다"), thumb=thumb, sub_color=RED, payload=self,
                   actions=acts + (Action("drop", "close", "목록에서 지우기"),))


class GetPanel(SidePanel):
    get_requested = Signal(str)                  # 입력칸의 글
    settings_requested = Signal()
    play_requested = Signal(str)
    reveal_requested = Signal(str)
    playlist_add_requested = Signal(str)
    job_finished = Signal(str)
    running_changed = Signal(int)
    enabled_toggled = Signal(bool)
    pause_streaming_toggled = Signal(bool)
    add_playlist_link_requested = Signal()
    add_liked_requested = Signal()
    check_now_requested = Signal()
    open_saved_requested = Signal()

    def __init__(self, store: AutoDownloadStore, thumbs: ThumbService, parent=None) -> None:
        super().__init__("받기", "유튜브 영상을 파일로 받아 두면 수업 때 인터넷이 느려도 끊기지 않습니다.",
                         "받은 영상 보러 가기", "내 영상 창에서 받은 영상을 봅니다", parent)
        self.store = store
        self.thumbs = thumbs
        self._jobs: list[JobRow] = []
        self._pause = True
        self._n = 0

        # ---- 링크 넣고 받기
        self.link = QLineEdit()
        self.link.setObjectName("lead")
        self.link.setPlaceholderText("받을 영상 링크")
        self.link.setToolTip("유튜브 영상 링크를 붙여 넣고 Enter · 재생목록 링크면 영상 여러 개를 한꺼번에 받을 수 있습니다 (⌘D)")
        self.link.setClearButtonEnabled(True)
        self.link.addAction(QIcon(icons.pixmap("link", "#8b8e99", 16)), QLineEdit.ActionPosition.LeadingPosition)
        self.link.returnPressed.connect(self._go)
        b = QPushButton("받기")
        b.setObjectName("primary")
        b.setToolTip("링크의 영상을 파일로 받기 시작합니다")
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.clicked.connect(self._go)
        self.btn_get = b
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.link, 1)
        top.addWidget(b)
        self.opts = QLabel("")
        self.opts.setObjectName("paneldesc")
        self.opts.setWordWrap(True)
        self.opts.setToolTip("받을 화질·자막·저장 폴더를 바꿉니다")
        self.opts.linkActivated.connect(lambda _h: self.settings_requested.emit())

        # ---- 지금 받는 중
        self.btn_more = icon_button("more", "받기 관리: 실패한 것 다시 받기 · 다 받은 것 지우기 · 유튜브 재생 중에는 쉬기 · 작업 기록")
        self.btn_more.clicked.connect(lambda: self._popup(self.more_menu(), self.btn_more))
        head1, _t, self.lbl_running = section("지금 받는 중", self.btn_more)
        self.status = QLabel("")
        self.status.setObjectName("paneldesc")
        self.status.setWordWrap(True)
        self.status.linkActivated.connect(lambda _h: self.enabled_toggled.emit(True))
        self.status.hide()
        self.list = RowList()
        self.list.setToolTip("받는 중 · 기다리는 영상 · 다 받은 영상 — 다 받은 영상은 두 번 누르면 재생, 오른쪽 클릭하면 더 많은 일")
        self.list.set_empty("아직 받는 영상이 없습니다.\n\n위 칸에 유튜브 링크를 붙여 넣고 ‘받기’를 누르세요. "
                            "유튜브 검색 결과를 오른쪽 클릭해도 담을 수 있습니다.")
        self.list.action_clicked.connect(self._on_action)
        self.list.itemDoubleClicked.connect(self._on_activated)
        self.list.itemActivated.connect(self._on_activated)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._row_menu)

        # ---- 작업 기록 (문제가 있을 때만 펼친다)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        self.log.setPlaceholderText("아직 기록이 없습니다")
        self.log.setFixedHeight(130)
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.log.setMinimumWidth(10)
        self.log.setToolTip("유튜브 내려받기 프로그램(yt-dlp)이 남기는 진행 기록입니다.\n"
                            "오류처럼 보이는 영어 문구가 있어도 위 목록에 '완료'로 나오면 정상입니다.\n"
                            "문제가 생겼을 때 오류 신고에 이 내용을 붙여 주면 도움이 됩니다.")
        b_log = icon_button("close", "작업 기록 닫기")
        b_log.clicked.connect(lambda: self.show_log(False))
        self.log_head, _t2, lbl = section("작업 기록", b_log)
        lbl.setText("문제 있을 때만 보세요")
        self.log.hide()
        self.log_head.hide()

        # ---- 새 영상 알아서 받기
        self.btn_connect = QPushButton("재생목록 연결")
        self.btn_connect.setObjectName("outlinesmall")
        self.btn_connect.setIcon(QIcon(icons.pixmap("plus", "#e7e8ec", 14)))
        self.btn_connect.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_connect.setToolTip("유튜브 재생목록 링크나 내 좋아요 목록을 연결하면, 새 영상이 생길 때마다 알아서 받습니다")
        self.btn_connect.clicked.connect(lambda: self._popup(self.connect_menu(), self.btn_connect))
        head2, _t3, _n = section("새 영상 알아서 받기", self.btn_connect)
        self.src_hint = QLabel("유튜브 재생목록을 연결하면 새로 올라온 영상을 앱이 켜져 있는 동안 받아 둡니다.")
        self.src_hint.setObjectName("paneldesc")
        self.src_hint.setWordWrap(True)
        self.sources = RowList()
        self.sources.setToolTip("새 영상을 확인하는 곳 · 스위치로 켜고 끄기 · 오른쪽 클릭: 지금 확인·연결 끊기")
        self.sources.action_clicked.connect(self._on_source_action)
        self.sources.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.sources.customContextMenuRequested.connect(self._source_menu)

        self.body.setSpacing(6)
        self.body.addLayout(top)
        self.body.addWidget(self.opts)
        self.body.addWidget(head1)
        self.body.addWidget(self.status)
        self.body.addWidget(self.list, 1)
        self.body.addWidget(self.log_head)
        self.body.addWidget(self.log)
        self.body.addWidget(head2)
        self.body.addWidget(self.src_hint)
        self.body.addWidget(self.sources)

        self._timer = QTimer(self)                # 걸린 시간 표시 (받는 중일 때만)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        store.changed.connect(self.refresh)
        thumbs.ready.connect(self._on_thumb)
        self.refresh()

    # ------------------------------------------------------------------ 링크
    def _go(self) -> None:
        text = self.link.text().strip()
        if not text:
            self.link.setFocus()
            return
        self.link.clear()
        self.get_requested.emit(text)

    def focus_link(self, url: str = "") -> None:
        if url:
            self.link.setText(url)
        self.link.setFocus()
        self.link.selectAll()

    def set_summary(self, text: str) -> None:
        self.opts.setText(f'{text.replace("&", "&amp;").replace("<", "&lt;")}&nbsp; '
                          '<a href="set" style="color:#fbbf24; text-decoration:none">바꾸기</a>')

    # ------------------------------------------------------------------ 작업
    def add_job(self, job, item: QueueItem | None = None, retry: Callable[[], None] | None = None) -> JobRow:
        """받기·녹화 작업을 목록에 올리고 시작한다. item 은 자동으로 받는 '기다리는 영상'."""
        j = JobRow(job, item, retry, self)
        j.updated.connect(self._on_updated)
        j.ended.connect(self._on_ended)
        job.log.connect(self.log.appendPlainText)
        self._jobs.insert(0, j)
        job.start()
        self.refresh()
        return j

    def running(self) -> list[JobRow]:
        return [j for j in self._jobs if j.state == "running"]

    def is_getting(self, url: str) -> bool:
        return any(j.job.req.url == url and j.kind == "받기" for j in self.running())

    def has_running(self) -> bool:
        return any(j.job.is_running() for j in self._jobs)

    def cancel_all(self) -> None:
        for j in self._jobs:
            if j.job.is_running():
                j.job.cancel()

    def _on_updated(self, j: JobRow) -> None:
        for i in range(self.list.count()):
            r = self.list.row_at(i)
            if r is not None and r.payload is j:
                self.list.set_row(self.list.item(i), j.row(self.thumbs))
                return

    def _on_ended(self, j: JobRow) -> None:
        # 자동으로 받은 것은 '기다리는 영상' 저장소가 완료·실패를 들고 있고, 취소한 것은 남기지 않는다
        if j.item is not None or j.state == "canceled":
            self._jobs.remove(j)
            j.deleteLater()
        elif j.path:
            self.thumbs.forget(j.path)
        self.refresh()
        self.job_finished.emit(j.path)

    def _tick(self) -> None:
        for j in self.running():
            self._on_updated(j)

    def _on_thumb(self, target: str) -> None:
        for i in range(self.list.count()):
            r = self.list.row_at(i)
            p = r.payload if r else None
            t = p.target() if isinstance(p, JobRow) else (self._item_target(p) if isinstance(p, QueueItem) else "")
            if t == target:
                self.list.viewport().update(self.list.visualItemRect(self.list.item(i)))

    @staticmethod
    def _item_target(q: QueueItem) -> str:
        return q.path if q.status == "done" and q.path else q.url

    # ------------------------------------------------------------------ 채우기
    def _queue_row(self, q: QueueItem) -> Row:
        thumb = lambda t=self._item_target(q): self.thumbs.pixmap(t)   # noqa: E731
        if q.status == "done":
            return Row(q.title or clean_title(Path(q.path).name), "받기 완료", thumb=thumb, sub_color=GREEN, payload=q,
                       actions=(Action("reveal", "folder", "저장한 파일을 폴더에서 보기"), Action("play", "play", "재생")))
        if q.status == "failed":
            return Row(q.label(), "취소함" if q.error == "취소됨" else "실패: " + q.error, thumb=thumb, sub_color=RED, payload=q,
                       actions=(Action("retry", "refresh", "다시 받기"), Action("drop", "close", "목록에서 지우기")))
        return Row(q.label(), q.source or "기다리는 중", thumb=thumb, payload=q,
                   hover_actions=(Action("first", "up", "다음 차례로 받기"),),
                   actions=(Action("drop", "close", "목록에서 빼기"),))

    def refresh(self) -> None:
        st = self.store
        running = self.running()
        mine = [j for j in self._jobs if j.state != "running"]
        by = {k: [q for q in st.items if q.status == k] for k in ("wait", "failed", "done")}
        failed = [j for j in mine if j.state == "failed"]
        done = [j for j in mine if j.state == "done"]
        sel = self.list.currentItem()
        r0 = self.list.row_at(self.list.row(sel)) if sel else None
        keep = r0.payload if r0 else None

        def fill() -> None:
            for j in running:
                self.list.add_row(j.row(self.thumbs), tip=j.title)
            for title, js, qs in (("차례를 기다리는 영상", [], by["wait"]), ("받지 못한 영상", failed, by["failed"]),
                                  ("다 받은 영상", done, by["done"][::-1])):
                if not js and not qs:
                    continue
                self.list.add_row(Row(title, head=True, count=str(len(js) + len(qs))))
                for j in js:
                    self.list.add_row(j.row(self.thumbs), tip=j.error or j.path)
                for q in qs:
                    self.list.add_row(self._queue_row(q), tip=q.url + (f"\n{q.error}" if q.error else ""))
            for i in range(self.list.count()):
                r = self.list.row_at(i)
                if keep is not None and r is not None and r.payload is keep:
                    self.list.setCurrentRow(i)

        self.list.refill(fill)
        self.lbl_running.setText(str(len(running)) if running else "")
        if running and not self._timer.isActive():
            self._timer.start()
        elif not running:
            self._timer.stop()
        if len(running) != self._n:
            self._n = len(running)
            self.running_changed.emit(self._n)

        self.sources.refill(lambda: [self.sources.add_row(self._source_row(s), tip=s.url + (
            f"\n오류: {s.last_error}" if s.last_error else "")) for s in st.sources])
        self.sources.setVisible(bool(st.sources))
        self.src_hint.setVisible(not st.sources)
        self.sources.setFixedHeight(min(3, len(st.sources)) * 48 + 2)
        self._show_status()

    @staticmethod
    def _source_row(s: Source) -> Row:
        if s.last_error:
            sub, color = s.last_error, RED
        elif not s.enabled:
            sub, color = "꺼 둠", ""
        else:
            sub, color = f"새 영상이 올라오면 받음 · {ago(s.last_check)}", ""
        name = s.name if s.kind == "playlist" else s.describe()
        return Row(name, sub, icon="list" if s.kind == "playlist" else "heart", sub_color=color, switch=s.enabled, payload=s)

    # ------------------------------------------------------------------ 상태
    def set_status(self, text: str) -> None:
        self._status = text
        self._show_status()

    def _show_status(self) -> None:
        """기다리는 영상이 있는데 받지 않고 있으면 그 까닭을 알려 준다."""
        text = getattr(self, "_status", "")
        waiting = any(q.status == "wait" for q in self.store.items)
        if not self.store.enabled and waiting:
            self.status.setText('차례대로 받기가 꺼져 있습니다. &nbsp;<a href="on" style="color:#fbbf24; '
                                'text-decoration:none">켜기</a>')
        elif text.startswith(("쉬는 중", "새 영상", "목록을 가져오는 중")):
            self.status.setText(text.replace("&", "&amp;").replace("<", "&lt;"))
        else:
            self.status.setText("")
        self.status.setVisible(bool(self.status.text()))

    def set_pause_streaming(self, on: bool) -> None:
        self._pause = bool(on)

    def show_log(self, on: bool) -> None:
        self.log.setVisible(on)
        self.log_head.setVisible(on)

    # ------------------------------------------------------------------ 메뉴
    @staticmethod
    def _popup(m: QMenu, w) -> None:
        m.popup(w.mapToGlobal(QPoint(w.width() - m.sizeHint().width(), w.height() + 4)))

    def _menu(self) -> QMenu:
        m = QMenu(self)
        m.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        return m

    def more_menu(self) -> QMenu:
        m = self._menu()
        c = self.store.counts()
        nf = c["failed"] + sum(1 for j in self._jobs if j.state == "failed" and j.retry)
        nd = c["done"] + sum(1 for j in self._jobs if j.state == "done")
        m.addAction("실패한 것 다시 받기" + (f" ({nf}개)" if nf else ""), self.retry_failed).setEnabled(nf > 0)
        m.addAction("다 받은 것 목록에서 지우기 (파일은 그대로)", self.clear_done).setEnabled(nd > 0)
        m.addSeparator()
        a = m.addAction("기다리는 영상을 차례대로 받기")
        a.setCheckable(True)
        a.setChecked(self.store.enabled)
        a.toggled.connect(self.enabled_toggled)
        a = m.addAction("유튜브 재생 중에는 쉬기 (수업 화면이 끊기지 않게)")
        a.setCheckable(True)
        a.setChecked(self._pause)
        a.toggled.connect(self._set_pause)
        m.addSeparator()
        m.addAction("받기 설정 (화질·자막·저장 폴더)…", self.settings_requested.emit)
        m.addAction("저장 폴더 열기", self.open_saved_requested.emit)
        a = m.addAction("작업 기록 보기")
        a.setCheckable(True)
        a.setChecked(self.log.isVisibleTo(self))
        a.toggled.connect(self.show_log)
        return m

    def _set_pause(self, on: bool) -> None:
        self._pause = on
        self.pause_streaming_toggled.emit(on)

    def connect_menu(self) -> QMenu:
        m = self._menu()
        m.addAction("유튜브 재생목록 링크…", self.add_playlist_link_requested.emit)
        m.addAction("내 유튜브 좋아요 · 나중에 볼 동영상…", self.add_liked_requested.emit)
        if self.store.sources:
            m.addSeparator()
            m.addAction("새 영상이 있는지 지금 확인", self.check_now_requested.emit)
        return m

    def retry_failed(self) -> None:
        for j in [j for j in self._jobs if j.state == "failed" and j.retry]:
            self._retry_job(j)
        self.store.retry()

    def clear_done(self) -> None:
        for j in [j for j in self._jobs if j.state == "done"]:
            self._drop_job(j)
        if not self.store.clear_done():
            self.refresh()

    def _drop_job(self, j: JobRow) -> None:
        if j in self._jobs and j.state != "running":
            self._jobs.remove(j)
            j.deleteLater()

    def _retry_job(self, j: JobRow) -> None:
        again = j.retry
        self._drop_job(j)
        if again:
            again()

    # ------------------------------------------------------------------ 줄 누르기
    def _on_action(self, key: str, _i: int, p: object) -> None:
        if isinstance(p, JobRow):
            if key == "cancel" and p.state == "running":
                p.text = "취소하는 중"
                p.job.cancel()
                self._on_updated(p)
            elif key == "retry":
                self._retry_job(p)
                self.refresh()
            elif key == "drop":
                self._drop_job(p)
                self.refresh()
        elif isinstance(p, QueueItem):
            if key == "retry":
                self.store.retry(p)
            elif key == "drop":
                self.store.remove(p)
            elif key == "first":
                self.store.move_to_front(p)
        path = getattr(p, "path", "")
        if key == "play" and path:
            self.play_requested.emit(path)
        elif key == "reveal" and path:
            self.reveal_requested.emit(path)

    def _on_activated(self, it) -> None:
        r = self.list.row_at(self.list.row(it))
        if r is not None and not r.head:
            self._on_action("play", 0, r.payload)

    def _row_menu(self, pos) -> None:
        it = self.list.itemAt(pos)
        r = self.list.row_at(self.list.row(it)) if it else None
        if r is None or r.head:
            return
        p = r.payload
        m = self._menu()
        for key, label in (("play", "재생"), ("reveal", "폴더에서 보기")):
            if any(a.key == key for a in r.actions):
                m.addAction(label, lambda k=key: self._on_action(k, 0, p))
        if getattr(p, "path", ""):
            m.addAction("재생목록에 담기", lambda: self.playlist_add_requested.emit(p.path))
        for key, label in (("cancel", "취소"), ("first", "다음 차례로 받기"), ("retry", "다시 받기")):
            if any(a.key == key for a in r.actions + r.hover_actions):
                m.addAction(label, lambda k=key: self._on_action(k, 0, p))
        url = p.url if isinstance(p, QueueItem) else p.job.req.url
        if url.startswith("http"):
            m.addAction("유튜브 링크 복사", lambda: QApplication.clipboard().setText(url))
        if not (isinstance(p, JobRow) and p.state == "running"):
            m.addSeparator()
            m.addAction("목록에서 지우기 (파일은 그대로)" if getattr(p, "path", "") else "목록에서 빼기",
                        lambda: self._on_action("drop", 0, p))
        m.popup(self.list.viewport().mapToGlobal(pos))

    def _on_source_action(self, key: str, _i: int, s: object) -> None:
        if key == "switch" and isinstance(s, Source):
            s.enabled = not s.enabled
            self.store.touch()

    def _source_menu(self, pos) -> None:
        it = self.sources.itemAt(pos)
        r = self.sources.row_at(self.sources.row(it)) if it else None
        if r is None:
            return
        s: Source = r.payload  # type: ignore[assignment]
        m = self._menu()
        if s.playlist:
            a = m.addAction(f"받은 영상은 ‘{s.playlist}’ 재생목록에 담깁니다".replace("&", "&&"))
            a.setEnabled(False)
            m.addSeparator()
        m.addAction("새 영상이 있는지 지금 확인", self.check_now_requested.emit)
        m.addAction("끄기" if s.enabled else "켜기", lambda: self._on_source_action("switch", 0, s))
        m.addSeparator()
        m.addAction("연결 끊기 (받은 파일은 그대로)", lambda: self.store.remove_source(s))
        m.popup(self.sources.viewport().mapToGlobal(pos))
