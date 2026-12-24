"""통영상 탐색기 창: 위치 막대 · 자주 쓰는 곳 · 썸네일 격자 · 크기 조절 · Space 큰 미리보기."""
from __future__ import annotations

import os
import sys
import threading

from PySide6.QtCore import QFileSystemWatcher, QObject, QSize, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QGuiApplication, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMainWindow, QMenu, QSlider, QSplitter, QStackedWidget, QToolButton, QVBoxLayout,
                               QWidget)

from classplayer import bootstrap, ipc
from classplayer.bootstrap import keys
from classplayer.explorer.core import (STRIP_FRAMES, Entry, check_new_name, fmt_duration, fmt_size,
                                       list_folder, quality_label, resolve_new_name, sidecar_renames, sort_entries)
from classplayer.explorer.engine import ThumbEngine
from classplayer.explorer.quicklook import QuickLook
from classplayer.explorer.view import SIZE_DEFAULT, SIZE_MAX, SIZE_MIN, FolderModel, GridView, TileDelegate
from classplayer.ui import icons
from classplayer.ui.theme import AMBER_DIM, BG, LINE, LINE2, MUTED, PANEL, RAISED, TOP

EXPLORER_QSS = f"""
QWidget#exbar {{ background: {TOP}; border-bottom: 1px solid {LINE}; }}
QWidget#exbar QToolButton {{ border: none; border-radius: 8px; min-width: 32px; min-height: 32px; background: transparent; }}
QWidget#exbar QToolButton:hover {{ background: {RAISED}; }}
QWidget#exbar QToolButton:disabled {{ background: transparent; }}
QListView#grid {{ background: {BG}; border: none; outline: 0; }}
QListWidget#places {{ background: {PANEL}; border: none; border-right: 1px solid {LINE}; outline: 0; padding: 6px 4px; }}
QListWidget#places::item {{ border-radius: 8px; padding: 5px 6px; margin: 1px 2px; }}
QListWidget#places::item:hover {{ background: #1f2026; }}
QListWidget#places::item:selected {{ background: {AMBER_DIM}; color: #fbbf24; }}
QLabel#exmsg {{ color: {MUTED}; font-size: 15px; background: {BG}; }}
QSplitter::handle {{ background: {LINE}; }}
QSlider#exsize {{ min-width: 140px; }}
QLabel#exhint {{ color: #6b6e79; }}
QWidget#exbar QComboBox {{ min-height: 28px; }}
QWidget#exbar QLineEdit {{ min-height: 30px; border-color: {LINE2}; }}
"""

ROLE_PATH = Qt.ItemDataRole.UserRole + 7
# 시험(자동 점검)에서는 창이 맨 앞이 아니어도 '활성'으로 본다 (터미널에서 띄우면 앞으로 안 나올 때가 있음)
_FORCE_ACTIVE = bool(os.environ.get("CLASSPLAYER_EXPLORER_FORCE_ACTIVE"))


def _mtime(folder: str) -> int:
    try:
        return os.stat(folder).st_mtime_ns
    except OSError:
        return 0


class _Lister(QObject):
    """폴더 읽기를 작업 스레드에서 (드라이브·네트워크 폴더는 몇 초 걸릴 수 있다)."""
    listed = Signal(int, str, object, str)
    drives = Signal(object)

    def list(self, folder: str, gen: int) -> None:
        def work() -> None:
            entries, err = list_folder(folder)
            self.listed.emit(gen, folder, entries, err)
        threading.Thread(target=work, name="cp-list", daemon=True).start()

    def scan_drives(self) -> None:
        def work() -> None:
            self.drives.emit(_find_drives())
        threading.Thread(target=work, name="cp-drives", daemon=True).start()


def _find_drives() -> list[tuple[str, str]]:
    """(이름, 경로). 윈도우: 드라이브 문자 + 볼륨 이름 (네트워크·CD 는 이름을 묻지 않음 — 끊긴 드라이브에서 멈출 수 있어서)."""
    out: list[tuple[str, str]] = []
    if sys.platform.startswith("win"):
        try:
            import ctypes
            k = ctypes.WinDLL("kernel32")
            k.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
            roots = os.listdrives() if hasattr(os, "listdrives") else [f"{c}:\\" for c in "CDEFGHIJKLMNOPQRSTUVWXYZ"
                                                                       if os.path.exists(f"{c}:\\")]
            for root in roots:
                t = k.GetDriveTypeW(root)
                label = ""
                if t in (2, 3):              # 이동식·고정 (구글 드라이브 G: 도 고정으로 보임)
                    label = bootstrap._volume_label(root[:2].upper())
                kind = {2: "이동식", 4: "네트워크", 5: "CD"}.get(t, "")
                name = f"{label or kind or '로컬 디스크'} ({root[:2]})"
                out.append((name, root))
        except Exception:  # noqa: BLE001
            pass
    elif sys.platform == "darwin":
        try:
            for d in sorted(os.scandir("/Volumes"), key=lambda d: d.name):
                if d.is_dir() and not os.path.islink(d.path) and not d.name.startswith("."):
                    out.append((d.name, d.path))
        except OSError:
            pass
        cs = os.path.expanduser("~/Library/CloudStorage")
        try:
            for d in sorted(os.scandir(cs), key=lambda d: d.name):
                if d.is_dir():
                    out.append((d.name.replace("GoogleDrive-", "구글 드라이브 ").split("-")[0]
                                if not d.name.startswith("GoogleDrive-") else
                                "구글 드라이브 " + d.name[len("GoogleDrive-"):], d.path))
        except OSError:
            pass
    return out


def _std(loc) -> str:
    return QStandardPaths.writableLocation(loc) or ""


class ExplorerWindow(QMainWindow):
    def __init__(self, settings, ffmpeg: str | None, ffprobe: str | None, cache_root) -> None:
        super().__init__()
        self.settings = settings
        q = settings.q
        self.setWindowTitle("통영상 탐색기 — ClassPlayer")
        self.setMinimumSize(720, 460)
        self.quitting = False
        self._folder = ""
        self._listed = ""                 # 작업 스레드가 목록을 불러온 폴더 (감시는 이 폴더에만 건다)
        self._folder_time = 0
        self._gen = 0
        self._back: list[str] = []
        self._fwd: list[str] = []
        self._select_after = ""
        self._keep_scroll: int | None = None
        self._hover_row = -1
        self.last_warning = ""
        self.last_rename: tuple[str, str, int] | None = None
        self._sort = str(q.value("explorer/sort", "name"))
        self.listed_at = 0.0
        self.list_ms = 0.0

        self.engine = ThumbEngine(ffmpeg, ffprobe, cache_root, parent=self)
        self.engine.thumb_ready.connect(self._on_thumb)
        self.engine.meta_ready.connect(self._on_meta)
        self.engine.frame_ready.connect(self._on_frame)
        threading.Thread(target=self.engine.cleanup, name="cp-cache-clean", daemon=True).start()

        self.lister = _Lister(self)
        self.lister.listed.connect(self._on_listed)
        self.lister.drives.connect(self._on_drives)
        self._drives: list[tuple[str, str]] = []

        # --- 격자
        self.model = FolderModel(self)
        self.delegate = TileDelegate(self.model, self)
        self.delegate.set_size(int(q.value("explorer/size", SIZE_DEFAULT)))
        self.view = GridView()
        self.view.setModel(self.model)
        self.view.setItemDelegate(self.delegate)
        self.view.set_cell(self.delegate.cell())
        self.view.hover_changed.connect(self._on_hover)
        self.view.viewport_changed.connect(self._schedule_visible)
        self.view.zoom_requested.connect(self._zoom_step)
        self.view.key_action.connect(self._on_key)
        # 이름 바꾸기: 입력칸이 닫힌 뒤에 처리 (대기열 연결)
        self.delegate.rename_requested.connect(self._rename_file, Qt.ConnectionType.QueuedConnection)
        self.view.doubleClicked.connect(lambda ix: self.activate(ix.row()))
        self.view.selectionModel().currentChanged.connect(self._on_current)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._context_menu)

        self.msg = QLabel()
        self.msg.setObjectName("exmsg")
        self.msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.msg.setWordWrap(True)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.view)
        self.stack.addWidget(self.msg)

        # --- 위쪽 막대
        def tb(name: str, tip: str, slot) -> QToolButton:
            b = QToolButton()
            b.setIcon(icons.icon(name))
            b.setIconSize(QSize(18, 18))
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(slot)
            return b

        self.btn_back = tb("left", keys("뒤로 (Backspace · Alt+←)"), self.go_back)
        self.btn_fwd = tb("right", "앞으로 (Alt+→)", self.go_forward)
        self.btn_up = tb("up", "위 폴더 (Alt+↑)", self.go_up)
        self.btn_refresh = tb("refresh", "새로 고침 (F5)", self.refresh)
        self.path_edit = QLineEdit()
        self.path_edit.setToolTip(keys("폴더 경로 — 고쳐 쓰고 Enter 로 이동 (⌘L)"))
        self.path_edit.returnPressed.connect(self._on_path_entered)
        self.sort_box = QComboBox()
        for label, key in (("이름순", "name"), ("최근 수정순", "date"), ("큰 파일순", "size")):
            self.sort_box.addItem(label, key)
        self.sort_box.setCurrentIndex(max(0, self.sort_box.findData(self._sort)))
        self.sort_box.setToolTip("정렬 (폴더는 항상 먼저)")
        self.sort_box.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sort_box.currentIndexChanged.connect(self._on_sort)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("이 폴더에서 찾기")
        self.filter_edit.setToolTip(keys("이름에 이 글자가 들어간 것만 보기 (⌘F)"))
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setFixedWidth(190)
        self.filter_edit.addAction(icons.icon("search", "#8b8e99"), QLineEdit.ActionPosition.LeadingPosition)
        self.filter_edit.textChanged.connect(self._on_filter)
        bar = QWidget()
        bar.setObjectName("exbar")
        hb = QHBoxLayout(bar)
        hb.setContentsMargins(10, 6, 10, 6)
        hb.setSpacing(6)
        for w in (self.btn_back, self.btn_fwd, self.btn_up):
            hb.addWidget(w)
        hb.addWidget(self.path_edit, 1)
        hb.addWidget(self.btn_refresh)
        hb.addSpacing(4)
        hb.addWidget(self.sort_box)
        hb.addWidget(self.filter_edit)

        # --- 자주 쓰는 곳
        self.places = QListWidget()
        self.places.setObjectName("places")
        self.places.setIconSize(QSize(16, 16))
        self.places.setMinimumWidth(150)
        self.places.itemClicked.connect(self._on_place)
        self.places.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.places.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.places.setTextElideMode(Qt.TextElideMode.ElideRight)

        split = QSplitter()
        split.addWidget(self.places)
        split.addWidget(self.stack)
        split.setStretchFactor(1, 1)
        split.setCollapsible(1, False)
        split.setSizes([190, 900])
        self.split = split
        st = q.value("explorer/split")
        if st is not None:
            split.restoreState(st)

        central = QWidget()
        cv = QVBoxLayout(central)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(0)
        cv.addWidget(bar)
        cv.addWidget(split, 1)
        self.setCentralWidget(central)

        # --- 아래 상태 줄
        self.count_label = QLabel()
        self.info_label = QLabel()
        self.hint = QLabel("Space 크게 보기 · Enter 플레이어에서 재생")
        self.hint.setObjectName("exhint")
        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setObjectName("exsize")
        self.size_slider.setRange(SIZE_MIN, SIZE_MAX)
        self.size_slider.setValue(self.delegate.size)
        self.size_slider.setToolTip(keys("썸네일 크기 (⌘+휠 · ⌘= / ⌘-)"))
        self.size_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.size_slider.valueChanged.connect(self.set_thumb_size)
        small = QLabel()
        small.setPixmap(icons.pixmap("grid", "#8b8e99", 12))
        big = QLabel()
        big.setPixmap(icons.pixmap("grid", "#8b8e99", 18))
        sb = self.statusBar()
        sb.addWidget(self.count_label)
        sb.addWidget(self.info_label, 1)
        sb.addPermanentWidget(self.hint)
        sb.addPermanentWidget(small)
        sb.addPermanentWidget(self.size_slider)
        sb.addPermanentWidget(big)

        # --- Space 미리보기
        self.ql = QuickLook(self, settings)
        self.ql.open_player.connect(self.open_in_player)
        self.ql.nav.connect(self._nav)
        self.ql.closed.connect(self._on_ql_closed)

        # --- 타이머 (모두 메인 스레드, 짧게)
        def timer(ms: int, slot, single: bool = True) -> QTimer:
            t = QTimer(self)
            t.setSingleShot(single)
            t.setInterval(ms)
            t.timeout.connect(slot)
            return t

        self._vis_timer = timer(35, self._update_visible)
        self._pv_timer = timer(110, self._apply_preview)        # 마우스가 스쳐 지나갈 때는 만들지 않게
        self._anim = timer(300, self._tick, single=False)       # 장면 넘김 0.3초
        self._ql_timer = timer(130, self._ql_follow)
        self._loading_timer = timer(180, self._show_loading)
        self._save_timer = timer(800, self._save_state)
        self._watch_timer = timer(700, self._on_folder_changed)
        self._prewarm = timer(400, self._maybe_prewarm, single=False)
        self._prefetch_timer = timer(700, self._maybe_prefetch, single=False)
        self._prefetch_timer.start()
        self.watcher = QFileSystemWatcher(self)
        self.watcher.directoryChanged.connect(lambda _p: self._watch_timer.start())

        # --- 단축키
        def sc(seq, slot) -> None:
            s = QShortcut(QKeySequence(seq), self)
            s.activated.connect(slot)

        sc("Alt+Left", self.go_back)
        sc("Alt+Right", self.go_forward)
        sc("Alt+Up", self.go_up)
        sc("F5", self.refresh)
        sc(QKeySequence.StandardKey.Refresh, self.refresh)
        sc("Ctrl+L", lambda: (self.path_edit.setFocus(), self.path_edit.selectAll()))
        sc("Ctrl+F", lambda: (self.filter_edit.setFocus(), self.filter_edit.selectAll()))
        sc("Ctrl+=", lambda: self._zoom_step(1))
        sc("Ctrl++", lambda: self._zoom_step(1))
        sc("Ctrl+-", lambda: self._zoom_step(-1))
        sc("Ctrl+W", self.close)
        if sys.platform == "darwin":
            sc("Ctrl+Up", self.go_up)
            sc("Ctrl+[", self.go_back)
            sc("Ctrl+]", self.go_forward)
        quit_act = QAction(self)
        quit_act.setShortcut(QKeySequence.StandardKey.Quit)
        quit_act.triggered.connect(self.quit_app)
        self.addAction(quit_act)

        QApplication.instance().applicationStateChanged.connect(self._on_app_state)
        self.setAcceptDrops(True)
        g = q.value("explorer/geometry")
        if g is not None:
            self.restoreGeometry(g)
        else:
            self.resize(1180, 760)
        self._build_places()
        self.lister.scan_drives()
        self._update_nav()

    # ------------------------------------------------------------------ 보이기 / 숨기기
    def present(self, folder: str = "", select: str = "") -> None:
        """플레이어가 '이 폴더 보여 줘' 할 때 (처음 띄울 때도)."""
        if select and not folder:
            folder = os.path.dirname(select)
        if folder and os.path.isdir(folder) and _norm(folder) != _norm(self._folder):
            self.navigate(folder, select=select)
        elif select:
            self.select_path(select)
        elif not self._folder:
            self.navigate(self._default_folder())
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        self.view.setFocus()
        if self._folder and self._listed == self._folder:
            self._watch(self._folder)          # (아직 불러오는 중이면 _on_listed 가 건다)
        if self.ql.player is None:
            self._prewarm.start()        # Space 가 바로 되게 mpv 를 미리 (사용자가 잠시 손을 뗐을 때 한 번)

    def _maybe_prefetch(self) -> None:
        """보이는 칸의 장면 넘김을 미리 만든다 — 탐색기 창이 앞에 있고(수업 화면인 플레이어를 보는 중이 아니고)
        사용자가 0.8초 넘게 손을 떼고 썸네일 일이 없을 때만. 한 번에 한 영상, 낮은 우선순위."""
        import time
        active = (self.isVisible() and not self.isMinimized()
                  and (_FORCE_ACTIVE or QApplication.applicationState() == Qt.ApplicationState.ApplicationActive))
        if not active:
            self.engine.set_prefetch([])
            return
        if time.monotonic() - self.view.last_input < 0.8 or self.view.state() == GridView.State.EditingState:
            return
        m = self.model
        vis = [m.entries[r] for r in self.view.visible_rows()]
        want = [e for e in vis if e.kind == "video" and not e.cloud and e.key not in m.failed
                and not self.engine.strip_ready(e.key) and len(m.frames.get(e.key) or {}) < STRIP_FRAMES]
        self.engine.set_prefetch(want)

    def _maybe_prewarm(self) -> None:
        """mpv 미리 만들기(맥 실측: 불러오기 0.18초는 작업 스레드지만 그동안 화면이 0.1초쯤 버벅이고, 만들기 0.02~0.09초)를
        사용자가 1.2초 넘게 조작하지 않고 썸네일 일도 없을 때 한다 → 스크롤 중에 버벅이지 않게."""
        import time
        if self.ql.player is not None:
            self._prewarm.stop()
            return
        if not self.isVisible() or self.engine.busy() or time.monotonic() - self.view.last_input < 1.2:
            return
        self._prewarm.stop()
        self.ql.preload()

    def _default_folder(self) -> str:
        last = str(self.settings.q.value("explorer/folder", "") or "")
        if last and os.path.isdir(last):
            return last
        for loc in (QStandardPaths.StandardLocation.MoviesLocation, QStandardPaths.StandardLocation.HomeLocation):
            d = _std(loc)
            if d and os.path.isdir(d):
                return d
        return os.path.expanduser("~")

    def closeEvent(self, e) -> None:  # noqa: N802
        """닫기 = 숨기기 (다음에 폴더 버튼을 누르면 바로 다시 보이게). 진짜 끝내기는 quit_app."""
        self._save_state()
        self.ql.close_preview()
        self.engine.set_preview(None)
        self.engine.set_prefetch([])
        self.engine.clear()
        self._unwatch()
        if self.quitting:
            self.ql.shutdown()
            self.engine.shutdown()
            e.accept()
            return
        e.ignore()
        self.hide()

    def quit_app(self) -> None:
        self.quitting = True
        self.close()
        QApplication.instance().quit()

    def _on_app_state(self, state) -> None:
        if state != Qt.ApplicationState.ApplicationActive and not _FORCE_ACTIVE:
            self.engine.set_prefetch([])     # 플레이어(수업 화면)로 가면 미리 만들기도 멈춤
            if self.ql.isVisible():
                self.ql.close_preview()      # 다른 프로그램(플레이어)을 누르면 미리보기 소리가 겹치지 않게

    def _save_state(self) -> None:
        q = self.settings.q
        q.setValue("explorer/geometry", self.saveGeometry())
        q.setValue("explorer/split", self.split.saveState())
        q.setValue("explorer/size", self.delegate.size)
        q.setValue("explorer/sort", self._sort)
        if self._folder:
            q.setValue("explorer/folder", self._folder)

    # ------------------------------------------------------------------ 폴더 이동
    def navigate(self, folder: str, select: str = "", push: bool = True, keep_view: bool = False) -> None:
        folder = os.path.abspath(os.path.expanduser(folder))
        if push and self._folder and _norm(folder) != _norm(self._folder):
            self._back.append(self._folder)
            self._fwd.clear()
        same = _norm(folder) == _norm(self._folder)
        if not same:
            self._unwatch()
            self._listed = ""
        if not keep_view:
            self.ql.close_preview()
        self._folder = folder
        self._gen += 1
        self._select_after = select
        self._keep_scroll = self.view.verticalScrollBar().value() if (same and keep_view) else None
        self.path_edit.setText(folder)
        self.setWindowTitle(f"{os.path.basename(folder.rstrip(os.sep)) or folder} — 통영상 탐색기")
        self._update_nav()
        if not keep_view:
            self.engine.clear()
            self.engine.set_preview(None)
            self.filter_edit.blockSignals(True)
            self.filter_edit.clear()
            self.model.filter = ""
            self.filter_edit.blockSignals(False)
            self.model.set_entries([])
            self.count_label.setText("")
            self.info_label.setText("")
            self._loading_timer.start()
        import time
        self.listed_at = time.perf_counter()
        self._folder_time = _mtime(folder)
        self.lister.list(folder, self._gen)
        self._remember_recent(folder)

    def _on_listed(self, gen: int, folder: str, entries: list, err: str) -> None:
        import time
        if gen != self._gen:
            return                       # 그사이 다른 폴더로 이동
        self.list_ms = (time.perf_counter() - self.listed_at) * 1000
        self._loading_timer.stop()
        self._listed = folder
        if self.isVisible():
            self._watch(folder)
            if _mtime(folder) != self._folder_time:
                self._watch_timer.start()      # 불러오는 동안(감시를 걸기 전) 파일이 들고 났다
        cur = self._current_entry()
        keep_path = self._select_after or (cur.path if cur else "")
        self.model.set_entries(sort_entries(entries, self._sort))
        if err:
            self._show_msg(err)
        elif not entries:
            self._show_msg("이 폴더에는 영상이나 하위 폴더가 없습니다")
        else:
            self.stack.setCurrentIndex(0)
        row = self.model.row_of_path(keep_path) if keep_path else -1
        if self._keep_scroll is not None:
            self.view.verticalScrollBar().setValue(self._keep_scroll)
        if row < 0 and self.model.entries and self._keep_scroll is None:
            row = 0
        if row >= 0:
            ix = self.model.index(row)
            self.view.selectionModel().setCurrentIndex(
                ix, self.view.selectionModel().SelectionFlag.ClearAndSelect)
            if self._keep_scroll is None:
                self.view.scrollTo(ix, GridView.ScrollHint.PositionAtCenter if self._select_after
                                   else GridView.ScrollHint.EnsureVisible)
        self._select_after = ""
        self._keep_scroll = None
        self._update_counts()
        self._update_visible()

    def _show_msg(self, text: str) -> None:
        self.msg.setText(text)
        self.stack.setCurrentIndex(1)

    def _show_loading(self) -> None:
        self._show_msg("불러오는 중…")

    def select_path(self, path: str) -> None:
        row = self.model.row_of_path(path)
        if row >= 0:
            ix = self.model.index(row)
            self.view.selectionModel().setCurrentIndex(ix, self.view.selectionModel().SelectionFlag.ClearAndSelect)
            self.view.scrollTo(ix, GridView.ScrollHint.PositionAtCenter)

    def refresh(self) -> None:
        if self._folder:
            self.navigate(self._folder, push=False, keep_view=True)

    def _on_folder_changed(self) -> None:
        if self.view.state() == GridView.State.EditingState:
            self._watch_timer.start()          # 이름을 쓰는 중이면 목록을 새로 고치지 않는다 (입력칸이 닫힘) → 뒤로 미룸
            return
        if self.isVisible() and self._folder:
            self.navigate(self._folder, push=False, keep_view=True)

    def _watch(self, folder: str) -> None:
        """폴더 감시. 감시를 걸면 그 자리에서 폴더를 열어 보므로, 작업 스레드가 목록을 불러온 뒤에만 부를 것
        (맥이 '폴더 접근 허용' 을 묻는 동안 화면 스레드가 붙잡힌다)."""
        if self.watcher.directories() == [folder]:
            return
        self._unwatch()
        try:
            self.watcher.addPath(folder)
        except Exception:  # noqa: BLE001
            pass

    def _unwatch(self) -> None:
        """윈도우에서 감시 중인 폴더는 이름 바꾸기·지우기가 막혀서, 숨길 때는 감시를 끈다."""
        d = self.watcher.directories()
        if d:
            self.watcher.removePaths(d)

    def go_back(self) -> None:
        if self._back:
            here = self._folder
            target = self._back.pop()
            self._fwd.append(here)
            self.navigate(target, select=here, push=False)
        else:
            self.go_up()

    def go_forward(self) -> None:
        if self._fwd:
            here = self._folder
            self._back.append(here)
            self.navigate(self._fwd.pop(), push=False)

    def go_up(self) -> None:
        parent = os.path.dirname(self._folder.rstrip("\\/")) if self._folder else ""
        if parent and _norm(parent) != _norm(self._folder):
            self.navigate(parent, select=self._folder)        # 올라가면 방금 있던 폴더를 골라 둔다

    def _update_nav(self) -> None:
        self.btn_back.setEnabled(bool(self._back) or bool(self._folder and os.path.dirname(self._folder.rstrip("\\/"))))
        self.btn_fwd.setEnabled(bool(self._fwd))
        parent = os.path.dirname(self._folder.rstrip("\\/")) if self._folder else ""
        self.btn_up.setEnabled(bool(parent) and _norm(parent) != _norm(self._folder))

    def _on_path_entered(self) -> None:
        t = self.path_edit.text().strip().strip('"')
        if os.path.isdir(t):
            self.navigate(t)
            self.view.setFocus()
        elif os.path.isfile(t):
            self.navigate(os.path.dirname(t), select=t)
            self.view.setFocus()
        else:
            self.path_edit.setText(self._folder)
            self.statusBar().showMessage("그런 폴더가 없습니다", 3000)

    def _remember_recent(self, folder: str) -> None:
        q = self.settings.q
        rec = q.value("explorer/recent", []) or []
        if isinstance(rec, str):
            rec = [rec]
        rec = [folder] + [r for r in rec if _norm(r) != _norm(folder)]
        q.setValue("explorer/recent", rec[:8])
        self._build_places()

    # ------------------------------------------------------------------ 자주 쓰는 곳
    def _build_places(self) -> None:
        q = self.settings.q
        L = self.places
        L.clear()

        def head(text: str) -> None:
            it = QListWidgetItem(text)
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            f = it.font()
            f.setPixelSize(11)
            f.setBold(True)
            it.setFont(f)
            it.setForeground(Qt.GlobalColor.gray)
            L.addItem(it)

        def place(label: str, path: str, icon: str = "folder", tip: str = "") -> None:
            if not path or not os.path.isdir(path):
                return
            it = QListWidgetItem(icons.icon(icon, "#c9a14a" if icon == "folder" else "#d9dbe3"), label)
            it.setData(ROLE_PATH, path)
            it.setToolTip(tip or path)
            L.addItem(it)

        head("자주 쓰는 곳")
        place("바탕화면", _std(QStandardPaths.StandardLocation.DesktopLocation), "home")
        place("다운로드", _std(QStandardPaths.StandardLocation.DownloadLocation), "download")
        place("동영상", _std(QStandardPaths.StandardLocation.MoviesLocation), "film")
        place("문서", _std(QStandardPaths.StandardLocation.DocumentsLocation))
        place("ClassPlayer 저장 폴더", self.settings.download_dir, "library", "받은 영상·녹화·녹음이 저장되는 폴더")
        libs = [p for p in self.settings.library_folders if os.path.isdir(p)]
        if libs:
            head("내 영상 폴더")
            for p in libs:
                place(os.path.basename(p.rstrip("\\/")) or p, p)
        rec = q.value("explorer/recent", []) or []
        if isinstance(rec, str):
            rec = [rec]
        rec = [r for r in rec if os.path.isdir(r)][:6]
        if rec:
            head("최근 폴더")
            for p in rec:
                place(os.path.basename(p.rstrip("\\/")) or p, p)
        if self._drives:
            head("드라이브")
            for name, p in self._drives:
                place(name, p, "drive")
        self._mark_place()

    def _mark_place(self) -> None:
        for i in range(self.places.count()):
            it = self.places.item(i)
            p = it.data(ROLE_PATH)
            if p and _norm(p) == _norm(self._folder):
                self.places.setCurrentItem(it)
                return
        self.places.clearSelection()

    def _on_drives(self, drives: list) -> None:
        self._drives = drives
        self._build_places()

    def _on_place(self, it: QListWidgetItem) -> None:
        p = it.data(ROLE_PATH)
        if p:
            self.navigate(p)
            self.view.setFocus()

    # ------------------------------------------------------------------ 썸네일
    def _schedule_visible(self) -> None:
        if not self._vis_timer.isActive():
            self._vis_timer.start()

    def _update_visible(self) -> None:
        """보이는 칸(+아래 한 화면)에 필요한 것만 요청. 스크롤로 지나간 것은 엔진이 버린다."""
        m = self.model
        need_t: list[Entry] = []
        need_m: list[Entry] = []
        for r in self.view.visible_rows(extra_pages=1.0):
            e = m.entries[r]
            if e.is_dir:
                continue
            if e.key not in m.thumbs and e.key not in m.failed and e.key not in m.cloud_shown:
                need_t.append(e)
            elif "dur" not in m.meta.get(e.key, {}) and not e.cloud and e.key not in m.failed:
                need_m.append(e)
        self.engine.request(need_t, need_m)

    def _on_thumb(self, key: str, img, meta) -> None:
        m = self.model
        if meta:
            m.meta[key] = {**m.meta.get(key, {}), **meta}
        if img.isNull():
            if meta and meta.get("cloud"):
                m.cloud_shown.add(key)
            else:
                m.failed.add(key)
        else:
            m.thumbs.put(key, QPixmap.fromImage(img))
        m.touch(key)
        cur = self._current_entry()
        if cur is not None and cur.key == key:
            self._update_info()

    def _on_meta(self, key: str, meta) -> None:
        self.model.meta[key] = {**self.model.meta.get(key, {}), **(meta or {})}
        self.model.touch(key)
        cur = self._current_entry()
        if cur is not None and cur.key == key:
            self._update_info()

    # ------------------------------------------------------------------ 장면 넘김 미리보기
    def _on_hover(self, row: int) -> None:
        self._hover_row = row
        self._pv_timer.start()

    def _on_current(self, cur, _prev) -> None:
        self._update_info()
        self._pv_timer.start()
        if self.ql.isVisible():
            self._ql_timer.start()

    def _current_entry(self) -> Entry | None:
        ix = self.view.currentIndex()
        return self.model.entry(ix.row()) if ix.isValid() else None

    def _apply_preview(self) -> None:
        m = self.model
        row = self._hover_row if self._hover_row >= 0 else (self.view.currentIndex().row()
                                                              if self.view.currentIndex().isValid() else -1)
        e = m.entry(row)
        if e is None or e.kind != "video" or e.cloud or e.key in m.failed:
            if m.active_key:
                old = m.active_key
                m.active_key, m.active_idx = "", -1
                m.touch(old)
            self.engine.set_preview(None)
            self._anim.stop()
            return
        if e.key == m.active_key:
            return
        old = m.active_key
        m.active_key, m.active_idx = e.key, -1
        if old:
            m.touch(old)
        fr = m.frames.get(e.key) or {}
        if len(fr) < STRIP_FRAMES:
            self.engine.set_preview(e, m.meta.get(e.key, {}).get("dur"), set(fr))
        else:
            self.engine.set_preview(None)
        if fr:
            m.active_idx = min(fr)
        m.touch(e.key)
        self._anim.start()

    def _tick(self) -> None:
        m = self.model
        fr = m.frames.get(m.active_key) if m.active_key else None
        if not fr:
            return
        idxs = sorted(fr)
        nxt = next((i for i in idxs if i > m.active_idx), idxs[0])
        if nxt != m.active_idx:
            m.active_idx = nxt
            m.touch(m.active_key)

    def _on_frame(self, key: str, idx: int, img) -> None:
        if img.isNull():
            return
        m = self.model
        d = m.frames.get(key)
        if d is None:
            d = {}
            m.frames.put(key, d)
        d[idx] = QPixmap.fromImage(img)
        if key == m.active_key:
            if m.active_idx < 0:
                m.active_idx = idx            # 첫 장면이 오면 바로 보여 준다
            m.touch(key)

    # ------------------------------------------------------------------ 크기
    def set_thumb_size(self, s: int) -> None:
        cur = self.view.currentIndex()
        self.delegate.set_size(s)
        self.view.set_cell(self.delegate.cell())
        if self.size_slider.value() != self.delegate.size:
            self.size_slider.blockSignals(True)
            self.size_slider.setValue(self.delegate.size)
            self.size_slider.blockSignals(False)
        if cur.isValid():
            self.view.scrollTo(cur, GridView.ScrollHint.EnsureVisible)
        self._schedule_visible()
        self._save_timer.start()

    def _zoom_step(self, d: int) -> None:
        self.set_thumb_size(self.delegate.size + d * 24)

    # ------------------------------------------------------------------ 키 · 열기
    def _on_key(self, action: str) -> None:
        if action == "space":
            self.toggle_quicklook()
        elif action == "enter":
            ix = self.view.currentIndex()
            if ix.isValid():
                self.activate(ix.row())
        elif action == "back":
            self.go_back()
        elif action == "rename":
            self.start_rename()
        elif action == "escape":
            if self.ql.isVisible():
                self.ql.close_preview()
            elif self.filter_edit.text():
                self.filter_edit.clear()

    def toggle_quicklook(self) -> None:
        if self.ql.isVisible():
            self.ql.close_preview()
            return
        e = self._current_entry()
        if e is None:
            return
        if e.is_dir:
            self.navigate(e.path)
            return
        self.ql.show_entry(e, anchor=self)
        self.activateWindow()                # 키보드는 계속 탐색기에서 (Space 로 닫기, 화살표로 다음)
        self.view.setFocus()

    def _ql_follow(self) -> None:
        e = self._current_entry()
        if self.ql.isVisible() and e is not None and not e.is_dir and \
                (self.ql.entry is None or self.ql.entry.path != e.path):
            self.ql.show_entry(e)

    def _nav(self, d: int) -> None:
        n = self.model.rowCount()
        if n == 0:
            return
        r = self.view.currentIndex().row() if self.view.currentIndex().isValid() else -1
        r = max(0, min(n - 1, r + d))
        ix = self.model.index(r)
        self.view.selectionModel().setCurrentIndex(ix, self.view.selectionModel().SelectionFlag.ClearAndSelect)
        self.view.scrollTo(ix)

    def _on_ql_closed(self) -> None:
        self.view.setFocus()

    def activate(self, row: int) -> None:
        e = self.model.entry(row)
        if e is None:
            return
        if e.is_dir:
            self.navigate(e.path)
        else:
            self.open_in_player(e.path)

    def open_in_player(self, path: str) -> None:
        """켜진 플레이어에 넘기고(앞으로 나옴), 없으면 플레이어를 새로 띄운다."""
        self.ql.close_preview()
        ok = ipc.send_message(ipc.instance_name(), {"open": [path]}, wait_ms=600)
        if not ok:
            ok = ipc.spawn_self(path) is not None
        self.statusBar().showMessage(("플레이어에서 재생: " if ok else "플레이어를 열지 못했습니다: ")
                                     + os.path.basename(path), 4000)

    def _context_menu(self, pos) -> None:
        ix = self.view.indexAt(pos)
        e = self.model.entry(ix.row()) if ix.isValid() else None
        menu = QMenu(self)
        if e is not None and not e.is_dir:
            menu.addAction("플레이어에서 재생", lambda: self.open_in_player(e.path))
            menu.addAction("크게 미리보기 (Space)", lambda: (self._select_row(ix.row()), self.toggle_quicklook()))
            menu.addAction("이름 바꾸기 (F2)", lambda: (self._select_row(ix.row()), self.start_rename()))
            menu.addSeparator()
        if e is not None and e.is_dir:
            menu.addAction("열기", lambda: self.navigate(e.path))
        target = e.path if e is not None else self._folder
        fm = "Finder 에서 보기" if sys.platform == "darwin" else "윈도우 탐색기에서 보기"
        menu.addAction(fm, lambda: _reveal(target))
        menu.addAction("경로 복사", lambda: QGuiApplication.clipboard().setText(target))
        menu.addSeparator()
        menu.addAction("새로 고침 (F5)", self.refresh)
        menu.exec(self.view.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------------ 이름 바꾸기
    def start_rename(self) -> None:
        """고른 파일의 이름 칸을 입력칸으로 (F2 · 오른쪽 클릭). 폴더는 하지 않는다 (라이브러리 폴더 경로가 깨지지 않게)."""
        ix = self.view.currentIndex()
        e = self.model.entry(ix.row()) if ix.isValid() else None
        if e is None or e.is_dir:
            return
        self.view.scrollTo(ix)
        self.view.edit(ix)

    def _rename_file(self, path: str, typed: str) -> None:
        """입력칸에서 Enter: 확인하고 바꾼다. 자막 파일도 함께, 썸네일 캐시는 옮기고, 플레이어 재생목록 경로도 고친다."""
        from PySide6.QtWidgets import QMessageBox
        folder, old_name = os.path.split(path)
        typed = typed.strip()
        if not typed or typed == old_name:
            return
        new_name, ext_changed = resolve_new_name(old_name, typed)
        err = check_new_name(new_name)
        if err:
            self._warn(f"{err}\n\n입력한 이름: {typed}")
            QTimer.singleShot(0, lambda: (self.select_path(path), self.start_rename()))
            return
        if ext_changed:
            ok = QMessageBox.question(
                self, "이름 바꾸기",
                f"확장자를 {os.path.splitext(old_name)[1]} 에서 {os.path.splitext(new_name)[1]} 로 바꾸면 "
                "파일이 열리지 않을 수 있습니다.\n그래도 바꿀까요?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if ok != QMessageBox.StandardButton.Yes:
                return
        new_path = os.path.join(folder, new_name)
        same_file = os.path.normcase(new_path) == os.path.normcase(path)     # 대소문자만 바꿈
        if os.path.exists(new_path) and not same_file:
            self._warn(f"같은 이름의 파일이 이미 있습니다:\n{new_name}")
            QTimer.singleShot(0, lambda: (self.select_path(path), self.start_rename()))
            return
        # 이 파일을 읽는 것을 모두 놓는다 (윈도우는 열린 파일 이름을 바꿀 수 없다)
        if self.ql.isVisible() and self.ql.entry is not None and os.path.normcase(self.ql.entry.path) == \
                os.path.normcase(path):
            self.ql.close_preview()
        self.engine.release_path(path)
        err_text = ""
        import time
        for attempt in range(5):
            try:
                os.rename(path, new_path)
                err_text = ""
                break
            except PermissionError as ex:          # 윈도우: 다른 프로그램이 열고 있음 → 잠깐 뒤 다시
                err_text = str(ex)
                time.sleep(0.12 * (attempt + 1))
            except OSError as ex:
                err_text = str(ex)
                break
        if err_text:
            self._warn("이름을 바꾸지 못했습니다. 플레이어에서 이 영상을 재생 중이거나 다른 프로그램이 "
                       f"쓰고 있을 수 있습니다.\n다른 영상을 열거나 프로그램을 닫은 뒤 다시 해 보세요.\n\n({err_text})")
            return
        subs = 0
        for a, b in sidecar_renames(folder, old_name, new_name):
            try:
                os.rename(a, b)
                subs += 1
            except OSError:
                pass
        self.last_rename = (path, new_path, subs)
        self._after_rename(path, new_path)
        self._tell_player_renamed(path, new_path)
        msg = f"이름을 바꿨습니다: {old_name} → {new_name}"
        if subs:
            msg += f" (자막 {subs}개도 함께)"
        self.statusBar().showMessage(msg, 6000)

    def _warn(self, text: str) -> None:
        """안내 대화상자. 자가 점검 중에는 멈추지 않게 기록만 한다."""
        self.last_warning = text
        if os.environ.get("CLASSPLAYER_EXPLORER_SELFTEST"):
            print(f"[explorer] 안내: {text}", file=sys.stderr, flush=True)
            return
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.warning(self, "이름 바꾸기", text)

    def _after_rename(self, old_path: str, new_path: str) -> None:
        """목록·메모리 캐시·디스크 캐시를 새 이름으로 (썸네일·장면을 다시 만들지 않게)."""
        m = self.model
        old = next((e for e in m.all if os.path.normcase(e.path) == os.path.normcase(old_path)), None)
        if old is None:
            self.refresh()
            return
        try:
            st = os.stat(new_path)
        except OSError:
            self.refresh()
            return
        ne = Entry(os.path.basename(new_path), new_path, False, st.st_size, st.st_mtime, old.kind, old.cloud)
        self.engine.move_cache(old.key, ne.key)
        for cache in (m.thumbs, m.frames):
            if old.key in cache:
                cache.put(ne.key, cache.pop(old.key))
        if old.key in m.meta:
            m.meta[ne.key] = m.meta.pop(old.key)
        for st_set in (m.failed, m.cloud_shown):
            if old.key in st_set:
                st_set.discard(old.key)
                st_set.add(ne.key)
        if m.active_key == old.key:
            m.active_key = ne.key
        m.all = [ne if e is old else e for e in m.all]
        m.set_entries(sort_entries(m.all, self._sort))
        self.select_path(new_path)
        self._update_counts()
        self._schedule_visible()

    def _tell_player_renamed(self, old_path: str, new_path: str) -> None:
        """플레이어의 재생목록·지금 재생 중인 파일 경로를 새 이름으로. 플레이어가 꺼져 있으면 재생목록 파일을 직접 고친다."""
        if ipc.send_message(ipc.instance_name(), {"renamed": [old_path, new_path]}, wait_ms=400):
            return
        if os.environ.get("CLASSPLAYER_TEST_SETTINGS"):
            return                                   # 시험 중엔 사용자의 재생목록을 건드리지 않는다
        try:
            from classplayer.library.playlist import PlaylistStore
            PlaylistStore().replace_path(old_path, new_path)
        except Exception as ex:  # noqa: BLE001
            print(f"[explorer] 재생목록 경로 고치기 실패: {ex}", file=sys.stderr)

    def _select_row(self, row: int) -> None:
        ix = self.model.index(row)
        self.view.selectionModel().setCurrentIndex(ix, self.view.selectionModel().SelectionFlag.ClearAndSelect)

    # ------------------------------------------------------------------ 정렬 · 찾기 · 정보
    def _on_sort(self) -> None:
        self._sort = str(self.sort_box.currentData())
        cur = self._current_entry()
        self.model.set_entries(sort_entries(self.model.all, self._sort))
        if cur is not None:
            self.select_path(cur.path)
        self._save_timer.start()
        self._schedule_visible()

    def _on_filter(self, text: str) -> None:
        cur = self._current_entry()
        self.model.set_filter(text)
        if cur is not None:
            self.select_path(cur.path)
        if self.model.rowCount() and not self.view.currentIndex().isValid():
            self._select_row(0)
        self._update_counts()
        self._schedule_visible()

    def _update_counts(self) -> None:
        dirs, vids, auds = self.model.counts()
        parts = []
        if vids:
            parts.append(f"영상 {vids}개")
        if auds:
            parts.append(f"소리 {auds}개")
        if dirs:
            parts.append(f"폴더 {dirs}개")
        clouds = sum(1 for e in self.model.entries if e.cloud)
        if clouds:
            parts.append(f"드라이브에만 있음 {clouds}개")
        self.count_label.setText("  " + " · ".join(parts) if parts else "")

    def _update_info(self) -> None:
        e = self._current_entry()
        if e is None or e.is_dir:
            self.info_label.setText(f"   {e.name}" if e is not None else "")
            return
        meta = self.model.meta.get(e.key, {})
        bits = [e.name, fmt_duration(meta.get("dur", 0)), quality_label(meta.get("w", 0), meta.get("h", 0)),
                fmt_size(e.size)]
        self.info_label.setText("   " + "  ·  ".join(b for b in bits if b))

    # ------------------------------------------------------------------ 끌어다 놓기
    def dragEnterEvent(self, e) -> None:  # noqa: N802
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:  # noqa: N802
        for u in e.mimeData().urls():
            p = u.toLocalFile()
            if os.path.isdir(p):
                self.navigate(p)
                return
            if os.path.isfile(p):
                self.navigate(os.path.dirname(p), select=p)
                return


def _norm(p: str) -> str:
    return os.path.normcase(os.path.abspath(p)).rstrip("\\/") if p else ""


def _reveal(path: str) -> None:
    import subprocess
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path] if os.path.isfile(path) else ["open", path])
        elif sys.platform.startswith("win"):
            if os.path.isfile(path):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            else:
                os.startfile(path)  # noqa: S606
        else:
            subprocess.Popen(["xdg-open", path if os.path.isdir(path) else os.path.dirname(path)])
    except OSError:
        pass
