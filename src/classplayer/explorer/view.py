"""탐색기 격자: 모델(폴더 항목 + 메모리 캐시), 칸 그리기(delegate), 목록 보기(마우스 올림·보이는 범위)."""
from __future__ import annotations

from collections import OrderedDict

from PySide6.QtCore import QAbstractListModel, QModelIndex, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeyEvent, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QLineEdit, QListView, QStyle, QStyledItemDelegate,
                               QStyleOptionViewItem)

from classplayer.explorer.core import STRIP_FRAMES, Entry, fmt_duration, fmt_size, quality_label
from classplayer.ui import icons
from classplayer.ui.theme import AMBER, AMBER_HOVER, MUTED, TEXT

ENTRY_ROLE = Qt.ItemDataRole.UserRole + 1
PAD = 7            # 칸 안쪽 여백
GAP = 6            # 칸 사이
SIZE_MIN, SIZE_MAX, SIZE_DEFAULT = 112, 400, 208


class LRU(OrderedDict):
    def __init__(self, cap: int) -> None:
        super().__init__()
        self.cap = cap

    def get(self, k, default=None):
        if k in self:
            self.move_to_end(k)
            return self[k]
        return default

    def put(self, k, v) -> None:
        self[k] = v
        self.move_to_end(k)
        while len(self) > self.cap:
            self.popitem(last=False)


class ByteLRU(OrderedDict):
    """그림 캐시: 개수가 아니라 메모리(바이트)로 제한 (큰 썸네일·고해상도 화면에서도 일정)."""

    def __init__(self, max_bytes: int) -> None:
        super().__init__()
        self.max_bytes = max_bytes
        self.bytes = 0

    def get(self, k, default=None):
        if k in self:
            self.move_to_end(k)
            return self[k]
        return default

    def put(self, k, pm: QPixmap) -> None:
        if k in self:
            self.bytes -= self._size(self[k])
        self[k] = pm
        self.move_to_end(k)
        self.bytes += self._size(pm)
        while self.bytes > self.max_bytes and len(self) > 1:
            _k, old = self.popitem(last=False)
            self.bytes -= self._size(old)

    def clear(self) -> None:
        super().clear()
        self.bytes = 0

    @staticmethod
    def _size(pm: QPixmap) -> int:
        return pm.width() * pm.height() * 4


class FolderModel(QAbstractListModel):
    """보이는 항목 목록 + 썸네일·장면·길이 메모리 캐시 (메인 스레드에서만 만짐)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.all: list[Entry] = []
        self.entries: list[Entry] = []
        self.row_of: dict[str, int] = {}
        self.filter = ""
        self.thumbs: LRU = LRU(360)                 # 키 → QPixmap (약 230KB 씩, 최대 80MB 남짓)
        self.frames: LRU = LRU(8)                   # 키 → {장면 번호: QPixmap} (최근 미리본 영상 몇 개)
        self.meta: dict[str, dict] = {}
        self.failed: set[str] = set()
        self.cloud_shown: set[str] = set()
        self.active_key = ""                        # 장면 넘김 중인 영상
        self.active_idx = -1                        # 지금 보이는 장면 번호 (-1 = 썸네일)

    # Qt 모델
    def flags(self, index: QModelIndex):
        f = super().flags(index)
        e = self.entry(index.row()) if index.isValid() else None
        if e is not None and not e.is_dir:
            f |= Qt.ItemFlag.ItemIsEditable            # 파일 이름 바꾸기 (F2 · 오른쪽 클릭)
        return f

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.entries)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.entries):
            return None
        e = self.entries[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return e.name                     # 글자를 치면 그 이름으로 이동 (keyboardSearch)
        if role == ENTRY_ROLE:
            return e
        if role == Qt.ItemDataRole.ToolTipRole:
            return self.tooltip(e)
        return None

    def tooltip(self, e: Entry) -> str:
        if e.is_dir:
            return f"{e.name}\n폴더 — 두 번 누르거나 Enter 로 열기"
        parts = [e.name]
        m = self.meta.get(e.key, {})
        info = [x for x in (fmt_duration(m.get("dur", 0)), quality_label(m.get("w", 0), m.get("h", 0)),
                            f"{m['w']}×{m['h']}" if m.get("w") else "", fmt_size(e.size)) if x]
        parts.append(" · ".join(info))
        if e.cloud:
            parts.append("드라이브에만 있는 파일 — 재생이 끊기지 않게 썸네일을 만들지 않습니다")
        parts.append("Space: 크게 미리보기 · Enter/두 번 누르기: 플레이어에서 재생")
        return "\n".join(parts)

    def set_entries(self, entries: list[Entry]) -> None:
        self.beginResetModel()
        self.all = entries
        self._apply_filter()
        self.active_key, self.active_idx = "", -1
        self.endResetModel()

    def set_filter(self, text: str) -> None:
        self.beginResetModel()
        self.filter = text.strip().casefold()
        self._apply_filter()
        self.endResetModel()

    def _apply_filter(self) -> None:
        f = self.filter
        self.entries = [e for e in self.all if f in e.name.casefold()] if f else list(self.all)
        self.row_of = {e.key or e.path: i for i, e in enumerate(self.entries)}

    def row_of_path(self, path: str) -> int:
        import os
        n = os.path.normcase(os.path.abspath(path))
        for i, e in enumerate(self.entries):
            if os.path.normcase(e.path) == n:
                return i
        return -1

    def touch(self, key: str) -> None:
        r = self.row_of.get(key)
        if r is not None:
            ix = self.index(r)
            self.dataChanged.emit(ix, ix, [Qt.ItemDataRole.DecorationRole])

    def entry(self, row: int) -> Entry | None:
        return self.entries[row] if 0 <= row < len(self.entries) else None

    def counts(self) -> tuple[int, int, int]:
        dirs = sum(1 for e in self.entries if e.is_dir)
        vids = sum(1 for e in self.entries if e.kind == "video")
        return dirs, vids, len(self.entries) - dirs - vids


def two_lines(fm: QFontMetrics, text: str, width: int) -> list[str]:
    """이름을 두 줄까지 (넘치면 둘째 줄 끝을 …). 띄어쓰기 없는 이름도 글자 단위로 자른다."""
    if fm.horizontalAdvance(text) <= width:
        return [text]
    lo, hi = 1, len(text)
    while lo < hi:                         # 첫 줄에 들어가는 가장 긴 앞부분
        mid = (lo + hi + 1) // 2
        if fm.horizontalAdvance(text[:mid]) <= width:
            lo = mid
        else:
            hi = mid - 1
    cut = lo
    sp = text.rfind(" ", 0, cut + 1)
    if sp > cut * 0.6:                      # 가능하면 띄어쓰기에서 줄바꿈
        cut = sp + 1
    first, rest = text[:cut].rstrip(), text[cut:].lstrip()
    return [first, fm.elidedText(rest, Qt.TextElideMode.ElideMiddle, width)]


RENAME_QSS = (f"QLineEdit#renameEdit {{ background: #101114; color: {TEXT}; border: 1px solid {AMBER}; "
              "border-radius: 5px; padding: 0 4px; min-height: 24px; max-height: 26px; font-size: 12px; "
              f"selection-background-color: {AMBER}; selection-color: #1b1206; }}")


class TileDelegate(QStyledItemDelegate):
    """칸 하나: 썸네일(또는 장면 넘김) · 길이 · 이름 두 줄. 미리 줄여 둔 그림을 써서 스크롤이 가볍다."""

    def __init__(self, model: FolderModel, parent=None) -> None:
        super().__init__(parent)
        self.model = model
        self.size = SIZE_DEFAULT
        self.dpr = 1.0
        self._scaled = ByteLRU(96 << 20)              # 칸 크기로 줄인 그림 (최대 96MB)
        self._lines: LRU = LRU(3000)
        self.font = QFont()
        self.font.setPixelSize(12)
        self.fm = QFontMetrics(self.font)
        self.badge_font = QFont()
        self.badge_font.setPixelSize(11)
        self.badge_font.setBold(True)

    def set_size(self, s: int) -> None:
        self.size = max(SIZE_MIN, min(SIZE_MAX, int(s)))
        self._scaled.clear()
        self._lines.clear()

    def img_size(self) -> tuple[int, int]:
        return self.size, round(self.size * 9 / 16)

    def cell(self) -> QSize:
        w, h = self.img_size()
        return QSize(w + 2 * PAD + GAP, PAD + h + 6 + 2 * self.fm.height() + PAD + GAP)

    # ------------------------------------------------------------------ 이름 바꾸기 (칸 안의 입력칸)
    rename_requested = Signal(str, str)      # 파일 경로, 입력한 새 이름 (창이 확인·바꾸기를 맡음)

    def _name_rect(self, cell: QRect) -> QRect:
        r = cell.adjusted(GAP // 2, GAP // 2, -(GAP - GAP // 2), -(GAP - GAP // 2))
        iw, ih = self.img_size()
        return QRect(r.x() + PAD - 2, r.y() + PAD + ih + 3, iw + 4, 26)

    def createEditor(self, parent, option, index):  # noqa: N802
        e: Entry | None = index.data(ENTRY_ROLE)
        if e is None or e.is_dir:
            return None
        ed = QLineEdit(parent)
        ed.setObjectName("renameEdit")
        ed.setStyleSheet(RENAME_QSS)
        ed.setProperty("path", e.path)
        ed.setToolTip("Enter: 바꾸기 · Esc: 그만두기 (확장자를 지우면 원래 확장자를 붙입니다)")
        return ed

    def setEditorData(self, editor, index) -> None:  # noqa: N802
        e: Entry | None = index.data(ENTRY_ROLE)
        if e is None:
            return
        editor.setText(e.name)
        stem = len(e.name) - len(e.name.rsplit(".", 1)[1]) - 1 if "." in e.name.strip(".") else len(e.name)
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, lambda: editor.setSelection(0, stem))   # 확장자 앞까지만 골라 둠 (윈도우 탐색기처럼)

    def updateEditorGeometry(self, editor, option, index) -> None:  # noqa: N802
        editor.setGeometry(self._name_rect(option.rect))

    def setModelData(self, editor, model, index) -> None:  # noqa: N802
        # 실제 바꾸기·오류 안내는 창이 입력칸이 닫힌 뒤에 한다 (여기서 대화상자를 띄우면 입력칸 닫힘과 얽힌다)
        self.rename_requested.emit(str(editor.property("path") or ""), editor.text())

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        return self.cell()

    def _fit(self, key: tuple, pm: QPixmap, w: int, h: int) -> QPixmap:
        """그림을 칸 크기에 맞춰 한 번만 부드럽게 줄여 둔다 (그릴 때마다 줄이지 않게)."""
        got = self._scaled.get(key)
        if got is not None:
            return got
        sdpr = self.dpr
        out = pm.scaled(int(w * sdpr), int(h * sdpr), Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)
        out.setDevicePixelRatio(sdpr)
        self._scaled.put(key, out)
        return out

    def paint(self, p: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        e: Entry | None = index.data(ENTRY_ROLE)
        if e is None:
            return
        dpr = p.device().devicePixelRatioF() if p.device() is not None else 1.0
        if abs(dpr - self.dpr) > 0.01:       # 창이 다른 배율의 모니터로 옮겨짐 → 다시 줄이기
            self.dpr = dpr
            self._scaled.clear()
        m = self.model
        r = option.rect.adjusted(GAP // 2, GAP // 2, -(GAP - GAP // 2), -(GAP - GAP // 2))
        sel = bool(option.state & QStyle.StateFlag.State_Selected)
        hov = bool(option.state & QStyle.StateFlag.State_MouseOver)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if sel:
            p.setPen(QColor(AMBER))
            p.setBrush(QColor("#2e2512"))
            p.drawRoundedRect(r.adjusted(0, 0, -1, -1), 9, 9)
        elif hov:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#22232a"))
            p.drawRoundedRect(r, 9, 9)
        iw, ih = self.img_size()
        box = QRect(r.x() + PAD, r.y() + PAD, iw, ih)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#0c0d10"))
        p.drawRoundedRect(box, 6, 6)

        if e.is_dir:
            s = int(min(iw, ih) * 0.62)
            pm = icons.pixmap("folder", "#f59e0b" if (sel or hov) else "#c9a14a", s)
            p.drawPixmap(box.center().x() - s // 2, box.center().y() - s // 2, pm)
        else:
            pm = None
            frame_idx = -1
            if e.key == m.active_key and m.active_idx >= 0:
                fr = m.frames.get(e.key)
                if fr and m.active_idx in fr:
                    pm, frame_idx = fr[m.active_idx], m.active_idx
            if pm is None:
                pm = m.thumbs.get(e.key)
            if pm is not None and not pm.isNull():
                tag = ("f", e.key, frame_idx) if frame_idx >= 0 else ("t", e.key)
                sp = self._fit(tag + (iw, ih), pm, iw, ih)
                sw = sp.width() / sp.devicePixelRatio()
                sh = sp.height() / sp.devicePixelRatio()
                p.drawPixmap(int(box.x() + (iw - sw) / 2), int(box.y() + (ih - sh) / 2), sp)
            else:
                name = "cloud" if e.cloud else ("music" if e.kind == "audio" else "film")
                s = int(min(iw, ih) * 0.42)
                col = "#5b5e69" if (e.key not in m.failed and not e.cloud) else "#8b8e99"
                p.drawPixmap(box.center().x() - s // 2, box.center().y() - s // 2, icons.pixmap(name, col, s))
                if e.cloud and iw >= 150:
                    p.setFont(self.badge_font)
                    p.setPen(QColor(MUTED))
                    p.drawText(box.adjusted(0, 0, 0, -6), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
                               "드라이브 파일")
            meta = m.meta.get(e.key) or {}
            dur = fmt_duration(meta.get("dur", 0))
            if dur:
                p.setFont(self.badge_font)
                bw = p.fontMetrics().horizontalAdvance(dur) + 10
                bh = p.fontMetrics().height() + 2
                br = QRect(box.right() - bw - 5, box.bottom() - bh - 5, bw, bh)
                p.setBrush(QColor(0, 0, 0, 185))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(br, 4, 4)
                p.setPen(QColor("#f2f3f5"))
                p.drawText(br, Qt.AlignmentFlag.AlignCenter, dur)
            if e.key == m.active_key:
                self._draw_progress(p, box, e.key)
        if option.state & QStyle.StateFlag.State_Editing:
            p.restore()
            return                                 # 이름 바꾸는 중: 입력칸이 이름 자리를 덮는다
        # 이름 두 줄
        tw = r.width() - 2 * PAD
        key = (e.name, tw)
        lines = self._lines.get(key)
        if lines is None:
            lines = two_lines(self.fm, e.name, tw)
            self._lines.put(key, lines)
        p.setFont(self.font)
        p.setPen(QColor(AMBER_HOVER if sel else TEXT))
        y = box.bottom() + 6
        for ln in lines:
            p.drawText(QRect(r.x() + PAD, y, tw, self.fm.height()), Qt.AlignmentFlag.AlignHCenter, ln)
            y += self.fm.height()
        p.restore()

    def _draw_progress(self, p: QPainter, box: QRect, key: str) -> None:
        """장면 넘김 위치: 아래쪽에 칸 N개 (만든 장면은 흐리게, 지금 장면은 호박색). 만드는 중 표시도 겸한다."""
        fr = self.model.frames.get(key) or {}
        n = STRIP_FRAMES
        gap = 2
        w = (box.width() - 12 - gap * (n - 1)) / n
        y = box.bottom() - 4
        for i in range(n):
            x = box.x() + 6 + i * (w + gap)
            if i == self.model.active_idx:
                c = QColor(AMBER)
            elif i in fr:
                c = QColor(255, 255, 255, 150)
            else:
                c = QColor(255, 255, 255, 45)
            p.fillRect(QRect(int(x), y, max(1, int(w)), 3), c)


class GridView(QListView):
    """아이콘 모드 목록. 마우스 올린 칸과 보이는 범위를 알려 준다."""

    hover_changed = Signal(int)          # 행 (-1 = 없음)
    viewport_changed = Signal()
    zoom_requested = Signal(int)         # +1 / -1 (Ctrl+휠)
    key_action = Signal(str)             # "space" | "enter" | "back" | "up"

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setMovement(QListView.Movement.Static)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setWrapping(True)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setUniformItemSizes(True)
        self.setSpacing(0)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setDragEnabled(False)
        self.setMouseTracking(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.verticalScrollBar().setSingleStep(48)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setObjectName("grid")
        self._hover = -1
        self.last_input = 0.0                # 마지막 마우스·키·스크롤 시각 (한가할 때만 무거운 준비를 하려고)

    def set_cell(self, size: QSize) -> None:
        self.setGridSize(size)
        self.verticalScrollBar().setSingleStep(max(24, size.height() // 3))

    def visible_rows(self, extra_pages: float = 0.0) -> range:
        """지금 보이는 행 범위 (+ 아래로 extra_pages 화면만큼 미리)."""
        n = self.model().rowCount() if self.model() else 0
        g = self.gridSize()
        if n == 0 or g.width() <= 0 or g.height() <= 0:
            return range(0)
        cols = max(1, self.viewport().width() // g.width())
        y0 = self.verticalScrollBar().value()
        vh = self.viewport().height()
        first = max(0, y0 // g.height())
        last = (y0 + int(vh * (1 + extra_pages))) // g.height()
        return range(min(n, first * cols), min(n, (last + 1) * cols))

    def _touch_input(self) -> None:
        import time
        self.last_input = time.monotonic()

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        self._touch_input()
        super().mouseMoveEvent(e)
        ix = self.indexAt(e.position().toPoint())
        row = ix.row() if ix.isValid() else -1
        if row != self._hover:
            self._hover = row
            self.hover_changed.emit(row)

    def leaveEvent(self, e) -> None:  # noqa: N802
        super().leaveEvent(e)
        if self._hover != -1:
            self._hover = -1
            self.hover_changed.emit(-1)

    def scrollContentsBy(self, dx: int, dy: int) -> None:  # noqa: N802
        self._touch_input()
        super().scrollContentsBy(dx, dy)
        self.viewport_changed.emit()
        if self._hover != -1:                         # 스크롤하면 마우스 아래 칸이 바뀐다
            pos = self.viewport().mapFromGlobal(self.cursor().pos())
            ix = self.indexAt(pos) if self.viewport().rect().contains(pos) else QModelIndex()
            row = ix.row() if ix.isValid() else -1
            if row != self._hover:
                self._hover = row
                self.hover_changed.emit(row)

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self.viewport_changed.emit()

    def wheelEvent(self, e) -> None:  # noqa: N802
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            d = e.angleDelta().y()
            if d:
                self.zoom_requested.emit(1 if d > 0 else -1)
            e.accept()
            return
        super().wheelEvent(e)

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        self._touch_input()
        k = e.key()
        if self.state() == QAbstractItemView.State.EditingState:
            # 이름 입력칸의 Enter·Esc 가 여기까지 올라온다 → '플레이어에서 재생' 등으로 쓰지 않는다
            if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape, Qt.Key.Key_Space):
                e.accept()
                return
        mods = e.modifiers()
        if k == Qt.Key.Key_Space and not (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)):
            self.key_action.emit("space")
            return
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.key_action.emit("enter")
            return
        if k == Qt.Key.Key_F2:
            self.key_action.emit("rename")
            return
        if k == Qt.Key.Key_Backspace:
            self.key_action.emit("back")
            return
        if k == Qt.Key.Key_Escape:
            self.key_action.emit("escape")
            return
        super().keyPressEvent(e)

    def row_at_global(self, gp: QPoint) -> int:
        ix = self.indexAt(self.viewport().mapFromGlobal(gp))
        return ix.row() if ix.isValid() else -1
