"""영상 라이브러리: 지정한 폴더를 훑어 목록을 만들고 검색한다."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QObject, QPoint, QRectF, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import (QAction, QActionGroup, QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath,
                           QPixmap)
from PySide6.QtWidgets import (QFileDialog, QFrame, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QPushButton)

from classplayer.bootstrap import AUDIO_EXTENSIONS, MEDIA_EXTENSIONS, NO_WINDOW, is_cloud_file
from classplayer.ui import icons
from classplayer.ui.now_playing import LIBRARY_COLOR
from classplayer.ui.side import THUMB, Action, ElideLabel, Row, RowList, SidePanel

THUMB_W = 96               # 캐시에 만들어 두는 썸네일 폭의 절반 (실제 192px)
SAVED_NAME = "받은 영상·녹화"   # 저장 폴더(받기·녹화·녹음)의 이름
REC_TAGS = ("[녹화", "[녹음")


@dataclass
class Entry:
    path: str
    name: str
    folder: str
    size: int
    mtime: float
    root: str = ""        # 이 파일을 찾은 폴더 (목록에서 폴더별로 묶을 때)


# 영상이 들어 있을 리 없는 폴더 (프로그램 코드·시스템 폴더). 통째로 건너뛴다.
SKIP_DIRS = {"node_modules", "__pycache__", "site-packages", ".git", ".venv", "venv", "AppData",
             "$RECYCLE.BIN", "System Volume Information", "bower_components"}
# 미리 받기로 저장한 파일 이름 끝: "제목 [유튜브ID].mp4"
_YTDLP_NAME = re.compile(r"\[[A-Za-z0-9_-]{11}\]\.[A-Za-z0-9]+$")
# 확장자가 영상과 겹치는 다른 파일 (예: .ts = 타입스크립트 코드) 은 내용을 보고 거른다
_SNIFF_EXT = {".ts", ".mts", ".m2ts"}


def is_app_saved(name: str) -> bool:
    """ClassPlayer 가 저장한 파일인지 (미리 받기 또는 녹화·녹음)."""
    return any(t in name for t in REC_TAGS) or bool(_YTDLP_NAME.search(name))


def is_downloaded_name(name: str) -> bool:
    """미리 받기(yt-dlp)로 저장한 파일 이름인지 (녹화·녹음 제외)."""
    return bool(_YTDLP_NAME.search(name)) and not any(t in name for t in REC_TAGS)


def clean_title(name: str) -> str:
    """목록에 보일 이름: 확장자와 받은 영상 끝의 유튜브 ID '[xxxxxxxxxxx]' 를 뺀다."""
    return (_YTDLP_NAME.sub("", name).rstrip() if is_downloaded_name(name) else "") or Path(name).stem


def looks_like_mpegts(path: str) -> bool:
    """.ts/.mts 파일이 진짜 MPEG-TS 영상인지 (타입스크립트 코드 파일은 아님).

    MPEG-TS 는 188바이트마다 0x47, 블루레이(M2TS)는 192바이트마다 4바이트 뒤에 0x47 이 나온다.
    """
    try:
        with open(path, "rb") as f:
            b = f.read(192 * 3 + 8)
    except OSError:
        return False
    ts = len(b) > 376 and b[0] == 0x47 and b[188] == 0x47 and b[376] == 0x47
    m2ts = len(b) > 388 and b[4] == 0x47 and b[196] == 0x47 and b[388] == 0x47
    return ts or m2ts


def _is_media_name(fn: str) -> bool:
    return not fn.startswith(".") and Path(fn).suffix.lower() in MEDIA_EXTENSIONS


def scan_folders(folders: list[str], max_files: int = 20000, saved_folders: list[str] | None = None) -> list[Entry]:
    """라이브러리 폴더(하위 폴더 포함)와 저장 폴더(맨 위만, 앱이 저장한 파일만)에서 영상·소리 파일을 찾는다.

    저장 폴더가 '다운로드'처럼 아무 파일이나 있는 곳이어도 미리 받기·녹화·녹음한 것만 목록에 나온다.
    """
    seen: set[str] = set()
    out: list[Entry] = []

    def add(full: str, fn: str, dirpath: str, root: str) -> bool:
        if full in seen:
            return True
        if Path(fn).suffix.lower() in _SNIFF_EXT and not looks_like_mpegts(full):
            return True
        seen.add(full)
        try:
            st = os.stat(full)
        except OSError:
            return True
        out.append(Entry(full, fn, os.path.basename(dirpath), st.st_size, st.st_mtime, root))
        return len(out) < max_files

    for root in folders:
        rp = Path(root)
        if not rp.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(rp):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS]
            for fn in filenames:
                if _is_media_name(fn) and not add(os.path.join(dirpath, fn), fn, dirpath, root):
                    return out
    for root in saved_folders or []:
        try:
            names = os.listdir(root)
        except OSError:
            continue
        for fn in names:
            if _is_media_name(fn) and is_app_saved(fn) and not add(os.path.join(root, fn), fn, root, root):
                return out
    out.sort(key=lambda e: e.mtime, reverse=True)
    return out


def _human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}PB"


def folder_times(dirs: list[str]) -> dict[str, int]:
    """폴더 → 수정 시각 (없는 폴더는 뺀다). 훑는 사이에 파일이 들고 났는지 견줄 때 쓴다."""
    out: dict[str, int] = {}
    for d in dirs:
        try:
            st = os.stat(d)
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode):
            out[d] = st.st_mtime_ns
    return out


class _ScanNotifier(QObject):
    # 몇 번째 훑기, 목록(훑지 못했으면 None), 이미 만들어 둔 썸네일·길이, 훑기 직전의 폴더 수정 시각
    done = Signal(int, object, object, object)
    thumb = Signal(str, str, float, bool)   # path, 썸네일 파일, 길이(초), 360도 여부


def badge_pixmap(jpg: str, dur: float, spherical: bool, audio: bool) -> QPixmap:
    """목록 썸네일: 둥근 모서리 + 왼쪽 위 360° 배지 + 오른쪽 아래 길이."""
    dpr = 2.0
    w, h = int(THUMB.width() * dpr), int(THUMB.height() * dpr)
    pm = QPixmap(w, h)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, w, h), 6 * dpr, 6 * dpr)
    p.setClipPath(clip)
    src = QPixmap(jpg) if jpg else QPixmap()
    if not src.isNull():
        scaled = src.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
        p.drawPixmap((w - scaled.width()) // 2, (h - scaled.height()) // 2, scaled)
    else:
        g = QLinearGradient(0, 0, w, h)
        g.setColorAt(0, QColor("#3b2f12" if audio else "#2c3e6b"))
        g.setColorAt(1, QColor("#1b1206" if audio else "#17213a"))
        p.fillRect(0, 0, w, h, g)
        ic = icons.pixmap("music" if audio else "play", "#fbbf24" if audio else "#8b8e99", 18, dpr)
        p.drawPixmap(QRectF((w - 18 * dpr) / 2, (h - 18 * dpr) / 2, 18 * dpr, 18 * dpr), ic, QRectF(ic.rect()))
    f = QFont()
    f.setPixelSize(int(10 * dpr))
    f.setBold(True)
    p.setFont(f)
    fm = p.fontMetrics()
    if dur:
        t = _fmt_dur(dur)
        tw = fm.horizontalAdvance(t) + int(8 * dpr)
        r = QRectF(w - tw - 3 * dpr, h - 15 * dpr - 3 * dpr, tw, 15 * dpr)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 170))
        p.drawRoundedRect(r, 4 * dpr, 4 * dpr)
        p.setPen(QColor("#ffffff"))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, t)
    if spherical:
        t = "360°"
        tw = fm.horizontalAdvance(t) + int(8 * dpr)
        r = QRectF(3 * dpr, 3 * dpr, tw, 15 * dpr)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#f59e0b"))
        p.drawRoundedRect(r, 4 * dpr, 4 * dpr)
        p.setPen(QColor("#1b1206"))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, t)
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def _fmt_dur(sec: float) -> str:
    s = int(sec)
    h, rem = divmod(s, 3600)
    m, ss = divmod(rem, 60)
    return f"{h}:{m:02d}:{ss:02d}" if h else f"{m:02d}:{ss:02d}"


class LibraryThumbs:
    """목록용 작은 썸네일과 길이를 ffmpeg/ffprobe 로 만들어 캐시한다."""

    def __init__(self, ffmpeg: str | None, ffprobe: str | None) -> None:
        self.ffmpeg, self.ffprobe = ffmpeg, ffprobe
        base = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation) or "/tmp")
        self.root = base / "libthumbs"
        self.root.mkdir(parents=True, exist_ok=True)

    def _key(self, path: str) -> str:
        try:
            mt = os.stat(path).st_mtime
        except OSError:
            mt = 0
        return hashlib.sha1(f"{path}|{mt}".encode()).hexdigest()[:16]

    def get(self, path: str) -> tuple[str, float, bool] | None:
        k = self.root / self._key(path)
        meta = k.with_suffix(".json")
        if not meta.exists():
            return None
        try:
            d = json.loads(meta.read_text())
        except Exception:  # noqa: BLE001
            return None
        if "sph" not in d:          # 예전 캐시: 360도 정보를 다시 만든다
            return None
        jpg = k.with_suffix(".jpg")
        return (str(jpg) if jpg.exists() else ""), float(d.get("duration", 0)), bool(d.get("sph"))

    def make(self, path: str) -> tuple[str, float, bool] | None:
        cached = self.get(path)
        if cached:
            return cached
        if is_cloud_file(path):
            return None
        k = self.root / self._key(path)
        dur = 0.0
        if self.ffprobe:
            try:
                out = subprocess.run([self.ffprobe, "-v", "quiet", "-show_entries", "format=duration", "-of", "json", path],
                                     capture_output=True, text=True, timeout=20, check=False,
                                     creationflags=NO_WINDOW).stdout
                dur = float(json.loads(out or "{}").get("format", {}).get("duration") or 0)
            except Exception:  # noqa: BLE001
                dur = 0.0
        audio = Path(path).suffix.lower() in AUDIO_EXTENSIONS
        sph = False
        if not audio:
            try:
                from classplayer.youtube.probe import probe_spherical
                sph = probe_spherical(self.ffprobe, path).is_spherical
            except Exception:  # noqa: BLE001
                sph = False
        jpg = k.with_suffix(".jpg")
        if self.ffmpeg:
            ss = max(0.0, min(dur * 0.1, 30.0)) if dur and not audio else 0.0
            try:
                subprocess.run([self.ffmpeg, "-y", "-v", "error", "-ss", f"{ss:.2f}", "-i", path, "-frames:v", "1",
                                "-vf", f"scale={THUMB_W * 2}:-2", "-q:v", "4", str(jpg)],
                               capture_output=True, timeout=60, check=False, creationflags=NO_WINDOW)
            except Exception:  # noqa: BLE001
                pass
        k.with_suffix(".json").write_text(json.dumps({"duration": dur, "sph": sph}))
        return (str(jpg) if jpg.exists() else ""), dur, sph


FILE_MANAGER = "Finder" if sys.platform == "darwin" else "탐색기"


def short_path(path: str) -> str:
    """홈 폴더는 ~ 로 줄여 보여 준다."""
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path.startswith(home) else path


def path_key(path: str) -> str:
    """같은 파일인지 견줄 때 쓰는 열쇠 (윈도우의 / 와 \\, 대소문자, 맥 한글 자모 차이를 없앤다)."""
    return unicodedata.normalize("NFC", os.path.normcase(os.path.normpath(path)))


class LibraryPanel(SidePanel):
    """'내 영상' 창: 찾기 + 폴더 추가 → 폴더별 묶음 → 영상 줄 (＋ 로 재생목록에 담기)."""

    play_requested = Signal(str)
    folders_changed = Signal(list)
    open_saved_requested = Signal()
    change_saved_requested = Signal()        # 저장 폴더 '바꾸기'
    explorer_requested = Signal(str)         # 폴더를 통영상 탐색기로
    playlist_toggle_requested = Signal(str)  # ＋ / ✓

    FILTERS = (("all", "모두 보기"), ("360", "360° 영상만"), ("saved", "받은 영상만"), ("rec", "녹화·녹음만"))

    def __init__(self, folders: list[str], extra_folders: list[str] | None = None, parent=None,
                 ffmpeg: str | None = None, ffprobe: str | None = None) -> None:
        super().__init__("내 영상", "이 컴퓨터에 있는 영상과 음악입니다. ＋를 누르면 재생목록에 담깁니다.",
                         "재생목록에서 순서 정하기", "담은 영상의 순서를 정하고 차례로 재생합니다", parent)
        self._folders = list(folders)
        self._extra = list(extra_folders or [])   # 저장 폴더처럼 항상 포함되는 폴더
        self._entries: list[Entry] = []
        self._by_path: dict[str, Entry] = {}
        self._items: dict[str, QListWidgetItem] = {}
        self._meta: dict[str, tuple[str, float, bool]] = {}    # 썸네일·길이·360도 (훑는 스레드가 미리 읽어 둔다)
        self._pix: OrderedDict[str, QPixmap] = OrderedDict()
        self._filter = "all"
        self._folder_filter = ""          # 이 폴더만 보기 ("" = 모든 폴더)
        self._now_playing = ""            # 여기서 재생 중인 파일 (파랑으로 표시)
        self._collapsed: set[str] = set()  # 접어 둔 폴더 묶음
        self._listed: set[str] = set()     # 고른 재생목록에 담겨 있는 파일 (path_key)
        self._list_name = ""
        self._scanned = False
        self.thumbs = LibraryThumbs(ffmpeg, ffprobe)
        self._thumb_gen = 0
        self._notifier = _ScanNotifier()
        self._notifier.done.connect(self._on_scanned)
        self._notifier.thumb.connect(self._on_thumb)

        self.search = QLineEdit()
        self.search.setObjectName("lead")
        self.search.setToolTip("파일 이름이나 폴더 이름으로 찾기 (⌘⇧F) · 띄어 쓴 낱말은 모두 들어간 것만")
        self.search.setPlaceholderText("내 영상 찾기")
        self.search.addAction(QIcon(icons.pixmap("search", "#8b8e99", 16)), QLineEdit.ActionPosition.LeadingPosition)
        self.a_filter = QAction(icons.icon("filter", "#9a9daa", "#fbbf24", 16), "골라 보기", self)
        self.a_filter.setToolTip("골라 보기: 360° 영상만 · 받은 영상만 · 녹화·녹음만 · 폴더 하나만")
        self.a_filter.triggered.connect(self._show_filter_menu)
        self.search.addAction(self.a_filter, QLineEdit.ActionPosition.TrailingPosition)
        self._type_timer = QTimer(self)          # 영상이 많으면 글자마다 다시 그리지 않고 다 친 뒤 한 번만
        self._type_timer.setSingleShot(True)
        self._type_timer.timeout.connect(self._apply_filter)
        self.search.textChanged.connect(lambda _t: self._type_timer.start(180 if len(self._entries) > 300 else 0))
        self.btn_add = QPushButton(" 폴더 추가")
        self.btn_add.setObjectName("outline")
        self.btn_add.setIcon(QIcon(icons.pixmap("plus", "#e7e8ec", 16)))
        self.btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_add.setToolTip("컴퓨터의 폴더를 골라 그 안의 영상·음악을 여기에 보여 줍니다 "
                                "(하위 폴더 포함 · 파일을 옮기거나 복사하지 않아요)")
        self.btn_add.clicked.connect(self.add_folder_dialog)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.search, 1)
        top.addWidget(self.btn_add)

        # 골라 보는 중일 때만 나오는 띠 (왜 일부만 보이는지 알 수 있게)
        self.strip = QFrame()
        self.strip.setObjectName("filterstrip")
        self.strip_text = ElideLabel("")
        b_all = QPushButton("모두 보기")
        b_all.setObjectName("mini")
        b_all.setToolTip("골라 보기를 풀고 모든 영상을 봅니다")
        b_all.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b_all.clicked.connect(self.clear_filters)
        sl = QHBoxLayout(self.strip)
        sl.setContentsMargins(10, 4, 4, 4)
        sl.addWidget(self.strip_text, 1)
        sl.addWidget(b_all)
        self.strip.hide()

        self.list = RowList()
        self.list.setToolTip("두 번 누르면 재생 · ＋ 재생목록에 담기 · 오른쪽 클릭: 다른 재생목록에 담기·폴더에서 보기")
        self.list.action_clicked.connect(self._on_action)
        self.list.head_clicked.connect(lambda root: self.toggle_collapsed(str(root)))
        self.list.itemActivated.connect(self._on_activated)
        self.list.itemDoubleClicked.connect(self._on_activated)

        self.body.addLayout(top)
        self.body.addWidget(self.strip)
        self.body.addWidget(self.list, 1)
        # 새로 고침 버튼 대신: 폴더 안 파일이 바뀌면(맨 위 단계) 잠시 뒤 다시 훑고, 앱으로 돌아올 때도 다시 훑는다
        self._last_scan = 0.0
        self._scan_no = 0
        self._scan_busy: tuple | None = None     # 지금 훑고 있는 폴더들
        self._scan_again = False
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(lambda _p: self._rescan_timer.start())
        self._rescan_timer = QTimer(self)
        self._rescan_timer.setSingleShot(True)
        self._rescan_timer.setInterval(1500)
        self._rescan_timer.timeout.connect(self.rescan)
        self._apply_filter()
        self.rescan()

    # ------------------------------------------------------------------ 폴더
    @property
    def folders(self) -> list[str]:
        return list(self._folders)

    def set_extra_folders(self, extra: list[str]) -> None:
        self._extra = list(extra)
        self.rescan()

    def is_library_folder(self, root: str) -> bool:
        return root in self._folders

    def _root_name(self, root: str) -> str:
        return (Path(root).name or root) if root in self._folders else SAVED_NAME

    @staticmethod
    def _open_dir(path: str) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def add_folder_dialog(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "내 영상에 보여 줄 폴더 고르기 (파일은 옮기지 않아요)")
        if d:
            self.add_folder(d)

    def add_folder(self, folder: str) -> None:
        if folder and folder not in self._folders:
            self._folders.append(folder)
            self.folders_changed.emit(self.folders)
            self.rescan()

    def remove_folder(self, folder: str, confirm: bool = True) -> None:
        """목록에서 폴더를 뺀다 (파일은 그대로)."""
        if folder not in self._folders:
            return
        if confirm:
            from PySide6.QtWidgets import QMessageBox
            n = sum(1 for e in self._entries if e.root == folder)
            r = QMessageBox.question(self, "폴더 빼기",
                                     f"‘{Path(folder).name or folder}’ 폴더를 내 영상에서 뺄까요?\n"
                                     f"(목록에서 {n}개가 사라집니다. 컴퓨터의 파일은 지우지 않습니다)")
            if r != QMessageBox.StandardButton.Yes:
                return
        self._folders.remove(folder)
        self._collapsed.discard(folder)
        if self._folder_filter == folder:
            self._folder_filter = ""
        self._apply_filter()
        self.folders_changed.emit(self.folders)
        self.rescan()

    def toggle_collapsed(self, root: str) -> None:
        if root in self._collapsed:
            self._collapsed.discard(root)
        else:
            self._collapsed.add(root)
        self._apply_filter()

    def folder_menu(self, root: str) -> QMenu:
        """폴더 제목 줄의 ⋯ (오른쪽 클릭도 같음)."""
        m = QMenu(self)
        m.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        saved = root not in self._folders
        m.addAction("펼치기" if root in self._collapsed else "접기", lambda: self.toggle_collapsed(root))
        if self._folder_filter == root:
            m.addAction("모든 폴더 보기", lambda: self.select_folder(""))
        else:
            m.addAction("이 폴더만 보기", lambda: self.select_folder(root))
        m.addSeparator()
        m.addAction("썸네일로 크게 보기 (통영상 탐색기)", lambda: self.explorer_requested.emit(root))
        m.addAction(f"{FILE_MANAGER}에서 열기",
                    self.open_saved_requested.emit if saved else lambda: self._open_dir(root))
        m.addSeparator()
        if saved:
            m.addAction("저장 폴더 바꾸기…", self.change_saved_requested.emit)
        else:
            m.addAction("내 영상에서 빼기… (파일은 그대로)", lambda: self.remove_folder(root))
        return m

    # ------------------------------------------------------------------ 골라 보기
    def set_filter(self, key: str) -> None:
        self._filter = key if key in dict(self.FILTERS) else "all"
        self._apply_filter()

    def select_folder(self, root: str) -> None:
        self._folder_filter = root
        self._collapsed.discard(root)
        self._apply_filter()

    def clear_filters(self) -> None:
        self._filter, self._folder_filter = "all", ""
        self._apply_filter()

    def filter_menu(self) -> QMenu:
        m = QMenu(self)
        m.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        g = QActionGroup(m)
        for key, label in self.FILTERS:
            a = m.addAction(label, lambda k=key: self.set_filter(k))
            a.setCheckable(True)
            a.setChecked(key == self._filter)
            g.addAction(a)
        roots = self._roots()
        if len(roots) > 1:
            m.addSeparator()
            g2 = QActionGroup(m)
            for root, label in [("", "모든 폴더")] + [(r, f"‘{self._root_name(r)}’만") for r in roots]:
                a = m.addAction(label.replace("&", "&&"), lambda r=root: self.select_folder(r))
                a.setCheckable(True)
                a.setChecked(root == self._folder_filter)
                g2.addAction(a)
        return m

    def _show_filter_menu(self) -> None:
        w = self.search
        self.filter_menu().popup(w.mapToGlobal(QPoint(w.width() - 30, w.height() + 4)))

    # ------------------------------------------------------------------ 훑기
    def maybe_rescan(self, min_gap: float = 20.0) -> None:
        """앱으로 돌아왔을 때 등: 마지막으로 훑은 지 min_gap 초가 지났으면 다시 훑는다."""
        if time.monotonic() - self._last_scan >= min_gap:
            self.rescan()

    def _watch(self, dirs: list[str]) -> None:
        """폴더 감시. 감시를 걸면 그 자리에서 폴더를 열어 보므로, 작업 스레드가 먼저 열어 본 폴더만 넘길 것
        (맥이 '폴더 접근 허용' 을 묻는 동안 화면 스레드가 붙잡혀 앱 창이 뜨지 않던 원인)."""
        have, want = set(self._watcher.directories()), set(dirs)
        if have - want:
            self._watcher.removePaths(sorted(have - want))
        if want - have:
            self._watcher.addPaths(sorted(want - have))

    def rescan(self) -> None:
        folders = list(dict.fromkeys(self._folders))
        saved = [d for d in dict.fromkeys(self._extra) if d not in folders]
        self._last_scan = time.monotonic()
        key = (tuple(folders), tuple(saved))
        if self._scan_busy == key:             # 같은 폴더를 훑는 중 (권한 창·느린 드라이브를 기다릴 때 쌓이지 않게)
            self._scan_again = True
            return
        self._scan_busy, self._scan_again = key, False
        self._scan_no += 1
        no = self._scan_no

        def work() -> None:
            entries, meta, times = None, {}, {}
            try:
                times = folder_times(folders + saved)
                found = scan_folders(folders, saved_folders=saved)
                for e in found:                # 캐시 파일 읽기도 여기서 (목록이 길면 화면이 멈칫하던 원인)
                    c = self.thumbs.get(e.path)
                    if c:
                        meta[e.path] = c
                entries = found
            finally:                           # 뜻밖의 오류가 나도 알려야 다음 훑기가 막히지 않는다
                self._notifier.done.emit(no, entries, meta, times)

        threading.Thread(target=work, daemon=True).start()

    def _on_scanned(self, no: int, entries: object, meta: object, times: object) -> None:
        if no != self._scan_no:                # 그사이 폴더를 넣거나 뺐다: 새로 훑은 결과를 쓴다
            return
        self._scan_busy = None
        dirs = dict(times)  # type: ignore[call-overload]
        self._watch(list(dirs))
        if self._scan_again:
            self.rescan()
        elif folder_times(list(dirs)) != dirs:     # 훑는 동안(감시를 걸기 전) 파일이 들고 났다
            self._rescan_timer.start()
        if entries is None:
            return
        same = self._scanned and entries == self._entries
        self._scanned = True
        self._entries = list(entries)  # type: ignore[arg-type]
        self._by_path = {e.path: e for e in self._entries}
        for path, m in dict(meta).items():  # type: ignore[arg-type]
            if self._meta.get(path) != m:
                self._meta[path] = m
                self._pix.pop(path, None)
        if self._folder_filter and self._folder_filter not in self._roots():
            self._folder_filter = ""
        if same:                               # 바뀐 것이 없으면 목록을 다시 채우지 않는다
            self._make_missing()
            return
        self._apply_filter()

    # ------------------------------------------------------------------ 목록
    def _roots(self) -> list[str]:
        """묶음 순서: 넣은 폴더 순서대로, 저장 폴더는 마지막."""
        return list(self._folders) + [d for d in dict.fromkeys(self._extra) if d not in self._folders]

    def _passes(self, e: Entry) -> bool:
        if self._folder_filter and e.root != self._folder_filter:
            return False
        f = self._filter
        if f == "360":
            m = self._meta.get(e.path)
            return bool(m and m[2])
        if f == "saved":
            return is_downloaded_name(e.name)
        if f == "rec":
            return any(t in e.name for t in REC_TAGS)
        return True

    def _apply_filter(self) -> None:
        tokens = [t for t in self.search.text().lower().split() if t]
        picking = bool(tokens) or self._filter != "all"
        groups: dict[str, list[Entry]] = {}
        for e in self._entries:
            if self._passes(e) and (not tokens or all(t in f"{e.name} {e.folder}".lower() for t in tokens)):
                groups.setdefault(e.root, []).append(e)
        sel = self.list.currentItem()
        keep = str(sel.data(Qt.ItemDataRole.UserRole) or "") if sel else ""
        self._items.clear()

        def fill() -> None:
            for root in self._roots():
                es = groups.get(root, [])
                saved = root not in self._folders
                if self._folder_filter and root != self._folder_filter:
                    continue
                if not es and (picking or saved):
                    continue                   # 빈 폴더도 제목은 보인다 (그래야 뺄 수 있다)
                fold = root in self._collapsed
                self.list.add_row(Row(
                    self._root_name(root), head=True, folded=fold, count=str(len(es)), payload=root,
                    actions=(Action("explorer", "grid", "이 폴더를 썸네일로 크게 보기 (통영상 탐색기 ⌘E)"),
                             Action("more", "more", "이 폴더만 보기 · 폴더 열기 · " + ("저장 폴더 바꾸기" if saved else "빼기")))),
                    tip=root + ("\n받기·녹화·녹음한 파일이 저장되는 폴더" if saved else "") + "\n누르면 접기·펼치기")
                if fold:
                    continue
                for e in es:
                    self._items[e.path] = self.list.add_row(self._row(e), e.path, e.path)

        self.list.refill(fill)
        if keep in self._items:
            self.list.setCurrentItem(self._items[keep])
        self._update_strip(sum(len(v) for v in groups.values()))
        if tokens:
            self.list.set_empty(f"‘{self.search.text().strip()}’에 맞는 영상이 없습니다.")
        elif self._filter != "all":
            self.list.set_empty("여기에 맞는 영상이 아직 없습니다.")
        elif not self._scanned:
            self.list.set_empty("영상을 찾는 중입니다…")
        else:
            self.list.set_empty("아직 영상이 없습니다.\n\n‘폴더 추가’로 수업 자료 폴더를 넣으면 그 안의 영상·음악이 "
                                "여기에 정리됩니다. 파일을 옮기거나 복사하지 않습니다.")
        self._make_missing()

    def _update_strip(self, n: int) -> None:
        parts = []
        if self._folder_filter:
            parts.append(f"‘{self._root_name(self._folder_filter)}’")
        if self._filter != "all":
            parts.append(dict(self.FILTERS)[self._filter].removesuffix("만"))
        self.strip.setVisible(bool(parts))
        self.strip_text.setText(f"{' · '.join(parts)}만 보는 중 ({n}개)" if parts else "")
        self.a_filter.setIcon(QIcon(icons.pixmap("filter", "#fbbf24" if parts else "#9a9daa", 16)))

    def _row(self, e: Entry) -> Row:
        audio = Path(e.name).suffix.lower() in AUDIO_EXTENSIONS
        m = self._meta.get(e.path)
        playing = e.path == self._now_playing
        kind = "소리" if audio else ("360° 영상" if m and m[2] else "")
        folder = e.folder
        if e.root not in self._folders:        # 저장 폴더: 폴더 이름 대신 어떻게 생긴 파일인지
            folder = "녹화·녹음" if any(t in e.name for t in REC_TAGS) else "받은 영상"
        on = path_key(e.path) in self._listed
        where = f"‘{self._list_name}’" if self._list_name else "재생목록"
        act = Action("add", "check", f"{where}에 담겨 있음 · 누르면 뺍니다", "#fbbf24") if on \
            else Action("add", "plus", f"{where}에 담기")
        return Row(clean_title(e.name), " · ".join(x for x in ("재생 중" if playing else "", kind, folder,
                                                             _human_size(e.size)) if x),
                   thumb=lambda p=e.path: self._pixmap(p), actions=(act,), payload=e.path,
                   playing=LIBRARY_COLOR if playing else "")

    def _pixmap(self, path: str) -> QPixmap:
        """썸네일은 보이는 줄만 그때그때 그린다 (목록이 길어도 가볍게)."""
        pm = self._pix.get(path)
        if pm is None:
            jpg, dur, sph = self._meta.get(path, ("", 0.0, False))
            pm = badge_pixmap(jpg, dur, sph, Path(path).suffix.lower() in AUDIO_EXTENSIONS)
            self._pix[path] = pm
            while len(self._pix) > 400:
                self._pix.popitem(last=False)
        else:
            self._pix.move_to_end(path)
        return pm

    def _refresh_row(self, path: str) -> None:
        item, e = self._items.get(path), self._by_path.get(path)
        if item is not None and e is not None:
            self.list.set_row(item, self._row(e))

    def _make_missing(self) -> None:
        """썸네일·길이가 아직 없는 것을 뒤에서 만든다."""
        todo = [p for p in self._items if p not in self._meta][:300]
        self._thumb_gen += 1
        if not todo:
            return
        gen = self._thumb_gen

        def work() -> None:
            for p in todo:
                if gen != self._thumb_gen:
                    return
                r = self.thumbs.make(p)
                if r:
                    self._notifier.thumb.emit(p, r[0], r[1], r[2])

        threading.Thread(target=work, daemon=True).start()

    def _on_thumb(self, path: str, jpg: str, dur: float, sph: bool) -> None:
        self._meta[path] = (jpg, dur, sph)
        self._pix.pop(path, None)
        self._refresh_row(path)

    # ------------------------------------------------------------------ 누르기
    def _on_action(self, key: str, i: int, payload: object) -> None:
        if key == "add":
            self.playlist_toggle_requested.emit(str(payload))
        elif key == "explorer":
            self.explorer_requested.emit(str(payload))
        elif key == "more":
            r = self.list.visualItemRect(self.list.item(i)) if i < self.list.count() else self.list.rect()
            self.folder_menu(str(payload)).popup(self.list.viewport().mapToGlobal(QPoint(r.right() - 200, r.bottom())))

    def _on_activated(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
        if path:
            self.play_requested.emit(str(path))

    def header_root(self, item: QListWidgetItem | None) -> str | None:
        """폴더 제목 줄이면 그 폴더 경로."""
        row = self.list.row_at(self.list.row(item)) if item is not None else None
        return str(row.payload) if row and row.head else None

    # ------------------------------------------------------------------ 다른 창과 맞추기
    def set_playlist(self, name: str, targets: list[str]) -> None:
        """고른 재생목록에 담긴 파일에 ✓ 표시, 아래 단추에 목록 이름과 개수."""
        new = {path_key(t) for t in targets if not t.startswith(("http://", "https://"))}
        changed = new ^ self._listed
        renamed = name != self._list_name
        self._listed, self._list_name = new, name
        if self.btn_next:
            self.btn_next.set_texts(note=f"{name} {len(targets)}개" if name else "")
        if changed or renamed:
            for path in self._items:
                if renamed or path_key(path) in changed:
                    self._refresh_row(path)

    def set_now_playing(self, path: str) -> None:
        """여기서 재생 중인 파일 표시 (출처가 내 영상이 아니면 "")."""
        old, self._now_playing = self._now_playing, path
        if old != path:
            self._refresh_row(old)
            self._refresh_row(path)

    def folder_label(self, path: str) -> str:
        """파일이 속한 폴더 이름 (저장 폴더면 '받은 영상·녹화')."""
        e = self._by_path.get(path)
        root = e.root if e else str(Path(path).parent)
        if root in self._extra and root not in self._folders:
            return SAVED_NAME
        return Path(root).name or root

    def reveal(self, path: str) -> None:
        """그 파일의 줄이 보이게: 폴더가 접혀 있으면 펴고, 걸러져 안 보이면 거르기를 풀고 스크롤."""
        e = self._by_path.get(path)
        if e is None:
            return
        if path not in self._items:
            self._collapsed.discard(e.root)
            self.search.blockSignals(True)
            self.search.clear()
            self.search.blockSignals(False)
            self._filter, self._folder_filter = "all", ""
            self._apply_filter()
        item = self._items.get(path)
        if item:
            self.list.setCurrentItem(item)
            self.list.scrollToItem(item, QListWidget.ScrollHint.PositionAtCenter)

    def reveal_saved(self) -> None:
        """저장 폴더 묶음(받은 영상·녹화)이 맨 위에 오게."""
        for i in range(self.list.count()):
            row = self.list.row_at(i)
            if row and row.head and row.payload not in self._folders:
                if row.folded:
                    self.toggle_collapsed(str(row.payload))
                self.list.scrollToItem(self.list.item(i), QListWidget.ScrollHint.PositionAtTop)
                return

    def neighbor(self, path: str, delta: int) -> str | None:
        """이전·다음 파일 (지금 보이는 목록 순서, 접힌 폴더·제목 줄은 건너뜀)."""
        order = list(self._items)
        if path not in order:                       # 찾기·골라 보기로 안 보이면 전체 순서에서
            order = [e.path for e in self._entries]
        if path not in order:
            return None
        j = order.index(path) + delta
        return order[j] if 0 <= j < len(order) else None

    def focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()
