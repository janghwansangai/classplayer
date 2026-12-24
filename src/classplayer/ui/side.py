"""옆 창 공통 틀 (시안 A '이름표 막대', design/sidebar_mockups.html, 2026-12-24 사용자 선택).

- RailButton  : 왼쪽 막대의 단추 (아이콘 + 이름, 받는 중 개수 배지, 재생 중 점)
- SidePanel   : 받기 · 내 영상 · 재생목록이 함께 쓰는 창 틀 (큰 제목 → 하는 일 한 줄 → 내용 → 다음 할 일 단추)
- RowList/Row : 세 창이 함께 쓰는 목록 줄 (썸네일 · 제목 · 설명 · 진행 막대 · 오른쪽 단추 · 스위치).
  줄마다 위젯을 만들지 않고 RowDelegate 가 직접 그려서 수천 줄이어도 가볍다.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
                               QSizePolicy, QStyle, QStyledItemDelegate, QStyleOptionButton, QStyleOptionToolButton, QToolButton, QToolTip,
                               QVBoxLayout, QWidget)

from classplayer.ui import icons
from classplayer.ui.now_playing import wrap_text
from classplayer.ui.theme import AMBER, AMBER_HOVER, LINE2, MUTED, TEXT

ROW = Qt.ItemDataRole.UserRole + 20
THUMB = QSize(76, 43)          # 목록 썸네일 크기
ACT = 28                       # 줄 오른쪽 단추 한 칸
PAD = 6


class ElideLabel(QLabel):
    """창 폭보다 긴 글은 '…'로 줄여 보여 주는 라벨 (전체 글은 툴팁). 패널 폭을 밀어내지 않는다."""

    def __init__(self, text: str = "", parent=None, mode=Qt.TextElideMode.ElideRight) -> None:
        super().__init__(parent)
        self._full = ""
        self._mode = mode
        self.setMinimumWidth(10)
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
        super().setText(self.fontMetrics().elidedText(self._full, self._mode, max(10, self.width())))


# ---------------------------------------------------------------------- 왼쪽 막대
class RailButton(QToolButton):
    """아이콘 아래에 이름이 붙은 단추. 오른쪽 위에 개수 배지, 왼쪽 위에 '여기서 재생 중' 점."""

    def __init__(self, icon_name: str, text: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("railbtn")
        self.setText(text)
        self._icon = icon_name
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._badge = 0
        self._dot = ""

    def set_badge(self, n: int) -> None:
        if n != self._badge:
            self._badge = n
            self.setAccessibleName(f"{self.text()} {n}개 받는 중" if n else self.text())
            self.update()

    def badge(self) -> int:
        return self._badge

    def set_dot(self, color: str) -> None:
        if color != self._dot:
            self._dot = color
            self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        # 아이콘과 글 사이 간격을 고르게 하려고 직접 그린다 (바탕은 QSS)
        p = QPainter(self)
        o = QStyleOptionToolButton()
        self.initStyleOption(o)
        o.text = ""
        self.style().drawComplexControl(QStyle.ComplexControl.CC_ToolButton, o, p, self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx = self.width() / 2
        on, over = self.isChecked(), self.underMouse()
        p.drawPixmap(QPointF(cx - 11, 10), icons.pixmap(self._icon, AMBER_HOVER if on else ("#d9dbe3" if over else "#9a9daa"), 22))
        f = QFont(self.font())
        f.setPixelSize(12)
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        p.setPen(QColor(AMBER_HOVER if on else (TEXT if over else "#b9bcc8")))
        p.drawText(QRectF(0, 36, self.width(), 18), Qt.AlignmentFlag.AlignCenter, self.text())
        if self._dot:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self._dot))
            p.drawEllipse(QPointF(cx - 19, 14), 3.5, 3.5)
        if self._badge:
            t = "99+" if self._badge > 99 else str(self._badge)
            f = QFont(self.font())
            f.setPixelSize(11)
            f.setBold(True)
            p.setFont(f)
            w = max(17.0, QFontMetricsF(f).horizontalAdvance(t) + 9)
            r = QRectF(cx + 9, 5, w, 17)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(AMBER))
            p.drawRoundedRect(r, 8.5, 8.5)
            p.setPen(QColor("#1b1206"))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, t)
        p.end()


# ---------------------------------------------------------------------- 창 틀
class _TextButton(QPushButton):
    """왼쪽 글 + 오른쪽 흐린 글 + 끝 아이콘. 폭이 모자라면 흐린 글부터, 그다음 왼쪽 글을 줄인다."""

    def __init__(self, text: str, icon_name: str, icon_color: str, name: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName(name)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(60)
        self._main, self._note = text, ""
        self._icon = (icon_name, icon_color)
        self.setAccessibleName(text)

    def set_texts(self, main: str | None = None, note: str | None = None) -> None:
        if main is not None:
            self._main = main
        if note is not None:
            self._note = note
        self.setAccessibleName(f"{self._main} {self._note}".strip())
        self.update()

    def texts(self) -> tuple[str, str]:
        return self._main, self._note

    def _order(self) -> bool:
        """흐린 글이 왼쪽 글 바로 뒤에 붙으면 True (재생목록 고르기), 오른쪽 끝이면 False."""
        return self.objectName() == "picker"

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        o = QStyleOptionButton()
        self.initStyleOption(o)
        o.text = ""
        self.style().drawControl(QStyle.ControlElement.CE_PushButton, o, p, self)
        r = QRectF(self.rect()).adjusted(12, 0, -10, 0)
        ic = icons.pixmap(self._icon[0], self._icon[1], 16)
        p.drawPixmap(QPointF(r.right() - 16, r.center().y() - 8), ic)
        r.setRight(r.right() - 22)
        bold = QFont(self.font())
        bold.setWeight(QFont.Weight.DemiBold)
        plain = QFont(self.font())
        plain.setWeight(QFont.Weight.Normal)
        fb, fp = QFontMetricsF(bold), QFontMetricsF(plain)
        mw = min(fb.horizontalAdvance(self._main), r.width())
        nw = min(fp.horizontalAdvance(self._note), max(0.0, r.width() - mw - 10)) if self._note else 0.0
        v = Qt.AlignmentFlag.AlignVCenter
        p.setFont(bold)
        p.setPen(QColor(TEXT if self.isEnabled() else "#5b5e69"))
        p.drawText(QRectF(r.left(), r.top(), mw + 1, r.height()), v | Qt.AlignmentFlag.AlignLeft,
                   fb.elidedText(self._main, Qt.TextElideMode.ElideRight, mw + 1))
        if nw > 24:
            p.setFont(plain)
            p.setPen(QColor(MUTED))
            t = fp.elidedText(self._note, Qt.TextElideMode.ElideRight, nw + 1)
            if self._order():
                p.drawText(QRectF(r.left() + mw + 8, r.top(), nw + 1, r.height()), v | Qt.AlignmentFlag.AlignLeft, t)
            else:
                p.drawText(QRectF(r.right() - nw - 1, r.top(), nw + 1, r.height()), v | Qt.AlignmentFlag.AlignRight, t)
        p.end()


class PickerButton(_TextButton):
    """'3교시 과학  영상 3개 ▾' — 재생목록 고르기."""

    def __init__(self, parent=None) -> None:
        super().__init__("", "chevdown", "#9a9daa", "picker", parent)
        self.setFixedHeight(36)


class NextButton(_TextButton):
    """창 맨 아래 '다음 할 일' 단추."""

    def __init__(self, text: str, parent=None) -> None:
        super().__init__(text, "chevright", AMBER_HOVER, "panelnext", parent)
        self.setFixedHeight(42)


class SidePanel(QWidget):
    """큰 제목 → 하는 일 한 줄 → 내용(self.body) → 다음 할 일 단추."""

    next_requested = Signal()

    def __init__(self, title: str, desc: str, next_text: str = "", next_tip: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("sidepanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumWidth(270)
        t = QLabel(title)
        t.setObjectName("paneltitle")
        d = QLabel(desc)
        d.setObjectName("paneldesc")
        d.setWordWrap(True)
        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(8)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 14)
        lay.setSpacing(0)
        lay.addWidget(t)
        lay.addSpacing(2)
        lay.addWidget(d)
        lay.addSpacing(12)
        lay.addLayout(self.body, 1)
        self.btn_next: NextButton | None = None
        if next_text:
            self.btn_next = NextButton(next_text)
            self.btn_next.setToolTip(next_tip or next_text)
            self.btn_next.clicked.connect(self.next_requested)
            lay.addSpacing(10)
            lay.addWidget(self.btn_next)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(348, 600)


def section(title: str, *widgets: QWidget) -> tuple[QWidget, QLabel, QLabel]:
    """'지금 받는 중 2 …… ⋯' 같은 묶음 제목 줄. (줄, 제목 라벨, 개수 라벨)"""
    box = QWidget()
    row = QHBoxLayout(box)
    row.setContentsMargins(0, 6, 0, 0)
    row.setSpacing(8)
    a, b = QLabel(title), QLabel("")
    a.setObjectName("sect")
    b.setObjectName("muted")
    row.addWidget(a)
    row.addWidget(b)
    row.addStretch(1)
    for w in widgets:
        row.addWidget(w)
    return box, a, b


def icon_button(name: str, tip: str, checkable: bool = False, size: int = 18) -> QToolButton:
    b = QToolButton()
    b.setObjectName("iconbtn")
    b.setIcon(icons.icon(name, "#9a9daa", AMBER_HOVER, size))
    b.setIconSize(QSize(size, size))
    b.setCheckable(checkable)
    b.setToolTip(tip)
    b.setAccessibleName(tip.split(" (")[0].split(" · ")[0])
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


# ---------------------------------------------------------------------- 목록 줄
@dataclass(frozen=True)
class Action:
    """줄 오른쪽 단추 하나."""

    key: str
    icon: str
    tip: str
    color: str = "#9a9daa"


@dataclass(eq=False)
class Row:
    """목록 한 줄에 그릴 것. 바뀌면 새 Row 를 만들어 RowList.set_row 로 넣는다."""

    title: str
    sub: str = ""
    head: bool = False                 # 묶음 제목 줄 (눌러서 접기·펼치기)
    folded: bool | None = None         # 제목 줄의 접힘 표시 (None = 접을 수 없음)
    count: str = ""
    num: str = ""                      # 재생목록 순서 번호
    thumb: Callable[[], QPixmap | None] | None = None
    icon: str = ""                     # 썸네일 대신 작은 아이콘
    sub_color: str = ""
    progress: float | None = None      # 0~1, -1 = 아직 모름
    right: str = ""                    # 오른쪽 글 ("72%")
    actions: tuple[Action, ...] = ()
    hover_actions: tuple[Action, ...] = ()   # 마우스를 올리거나 고른 줄에만 (목록이 어수선하지 않게)
    switch: bool | None = None
    playing: str = ""                  # 재생 중 표시 색
    payload: object = None

    def height(self) -> int:
        return 36 if self.head else (56 if self.thumb else 48)


class RowDelegate(QStyledItemDelegate):
    def sizeHint(self, _opt, idx) -> QSize:  # noqa: N802
        row = idx.data(ROW)
        return QSize(60, row.height() if isinstance(row, Row) else 30)

    def helpEvent(self, e, view, opt, idx) -> bool:  # noqa: N802
        if e.type() == QEvent.Type.ToolTip and isinstance(view, RowList):
            a = view.action_at(e.pos())
            if a:
                QToolTip.showText(e.globalPos(), a[1].tip, view)
                return True
        return super().helpEvent(e, view, opt, idx)

    def paint(self, p: QPainter, opt, idx) -> None:
        row = idx.data(ROW)
        if not isinstance(row, Row):
            super().paint(p, opt, idx)
            return
        view: RowList = self.parent()  # type: ignore[assignment]
        r = QRectF(opt.rect)
        hover = view.hover_row == idx.row()
        sel = bool(opt.state & QStyle.StateFlag.State_Selected)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setPen(Qt.PenStyle.NoPen)
        if row.head:
            self._head(p, r, row, view, idx.row(), hover, opt.font)
            p.restore()
            return
        box = r.adjusted(0, 1, -1, -1)
        if row.playing:
            c = QColor(row.playing)
            c.setAlpha(62 if hover else 46)
            p.setBrush(c)
            p.drawRoundedRect(box, 8, 8)
        elif sel or hover:
            p.setBrush(QColor("#26272e" if sel else "#202127"))
            p.drawRoundedRect(box, 8, 8)
        if sel and view.hasFocus():            # 키보드로 고를 때 지금 줄이 보이게
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(LINE2), 1))
            p.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        x = r.left() + PAD
        cy = r.center().y()
        if row.num:
            p.setPen(QColor(row.playing or MUTED))
            p.setFont(opt.font)
            w = max(18.0, QFontMetricsF(opt.font).horizontalAdvance(row.num) + 2)
            p.drawText(QRectF(x, r.top(), w, r.height()), Qt.AlignmentFlag.AlignCenter, row.num)
            x += w + 6
        if row.thumb:
            pm = row.thumb()
            t = QRectF(x, cy - THUMB.height() / 2, THUMB.width(), THUMB.height())
            if pm is not None and not pm.isNull():
                p.drawPixmap(t, pm, QRectF(pm.rect()))
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor("#26272e"))
                p.drawRoundedRect(t, 6, 6)
            x += THUMB.width() + 10
        elif row.icon:
            p.drawPixmap(QPointF(x + 1, cy - 9), icons.pixmap(row.icon, "#9a9daa", 18))
            x += 28
        right = view.paint_side(p, r, row, idx.row())
        self._texts(p, QRectF(x, r.top() + 3, max(20.0, right - x - 6), r.height() - 6), row, opt.font)
        p.restore()

    @staticmethod
    def _head(p: QPainter, r: QRectF, row: Row, view: RowList, i: int, hover: bool, font: QFont) -> None:
        r = r.adjusted(0, 6, 0, 0)
        if hover and row.folded is not None:
            p.setBrush(QColor("#1f2026"))
            p.drawRoundedRect(r.adjusted(0, 0, -1, 0), 8, 8)
        x = r.left() + 2
        if row.folded is not None:
            p.drawPixmap(QPointF(x, r.center().y() - 6),
                         icons.pixmap("chevright" if row.folded else "chevdown", "#8b8e99", 12))
            x += 17
        right = view.paint_side(p, r, row, i)
        f = QFont(font)
        f.setBold(True)
        fm = QFontMetricsF(f)
        cw = QFontMetricsF(font).horizontalAdvance(row.count) + 8 if row.count else 0
        w = max(20.0, right - x - 4 - cw)
        t = fm.elidedText(row.title, Qt.TextElideMode.ElideRight, w)
        v = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        p.setFont(f)
        p.setPen(QColor(TEXT))
        p.drawText(QRectF(x, r.top(), w + 2, r.height()), v, t)
        p.setFont(font)
        p.setPen(QColor(MUTED))
        p.drawText(QRectF(x + fm.horizontalAdvance(t) + 8, r.top(), cw + 4, r.height()), v, row.count)

    @staticmethod
    def _texts(p: QPainter, r: QRectF, row: Row, font: QFont) -> None:
        f = QFont(font)
        if row.playing:
            f.setWeight(QFont.Weight.DemiBold)
        small = QFont(font)
        small.setPixelSize(12)
        fm, fs = QFontMetricsF(f), QFontMetricsF(small)
        lh, sh = fm.lineSpacing(), fs.lineSpacing()
        bar = 9.0 if row.progress is not None else 0.0
        room = r.height() - bar - (sh if row.sub else 0)
        t_lines = wrap_text(row.title, f, fm, r.width(), max(1, min(2, int((room + 1) // lh))))
        left = r.height() - bar - lh * len(t_lines)
        s_lines = wrap_text(row.sub, small, fs, r.width(), max(1, min(2, int((left + 1) // sh)))) if row.sub else []
        y = r.top() + max(0.0, (r.height() - bar - lh * len(t_lines) - sh * len(s_lines)) / 2)
        p.setFont(f)
        p.setPen(QColor(AMBER_HOVER if row.playing == AMBER else ("#93c5fd" if row.playing else TEXT)))
        for ln in t_lines:
            p.drawText(QPointF(r.left(), y + fm.ascent()), ln)
            y += lh
        if row.progress is not None:
            track = QRectF(r.left(), y + 3, r.width(), 4)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#33343c"))
            p.drawRoundedRect(track, 2, 2)
            if row.progress > 0:
                p.setBrush(QColor(AMBER))
                p.drawRoundedRect(QRectF(track.left(), track.top(), max(4.0, track.width() * min(1.0, row.progress)), 4), 2, 2)
            y += bar
        p.setFont(small)
        p.setPen(QColor(row.sub_color or ("#d9b25a" if row.playing == AMBER else MUTED)))
        for ln in s_lines:
            p.drawText(QPointF(r.left(), y + fs.ascent()), ln)
            y += sh


class RowList(QListWidget):
    """Row 를 보여 주는 목록. 줄 오른쪽 단추를 누르면 action_clicked(단추 이름, 줄 번호, payload)."""

    action_clicked = Signal(str, int, object)
    head_clicked = Signal(object)              # 제목 줄을 누름 (payload)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("rows")
        self.setItemDelegate(RowDelegate(self))
        self.setMouseTracking(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(18)
        self.hover_row = -1
        self._hover_since = 0.0
        self._mouse = QPoint(-1, -1)
        self._press: tuple[int, str] | None = None
        self._empty = ""

    # ------------------------------------------------------------------ 채우기
    def add_row(self, row: Row, data: object = None, tip: str = "") -> QListWidgetItem:
        it = QListWidgetItem(row.title)        # 글은 화면 읽기 프로그램·글자 눌러 찾기용 (그리기는 RowDelegate)
        it.setData(ROW, row)
        if data is not None:
            it.setData(Qt.ItemDataRole.UserRole, data)
        if tip:
            it.setToolTip(tip)
        it.setSizeHint(QSize(60, row.height()))
        if row.head:
            it.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.addItem(it)
        return it

    @staticmethod
    def set_row(it: QListWidgetItem, row: Row) -> None:
        it.setData(ROW, row)
        if it.text() != row.title:
            it.setText(row.title)

    def row_at(self, i: int) -> Row | None:
        it = self.item(i)
        r = it.data(ROW) if it else None
        return r if isinstance(r, Row) else None

    def set_empty(self, text: str) -> None:
        """목록이 비었을 때 보여 줄 안내."""
        if text != self._empty:
            self._empty = text
            self.viewport().update()

    def paintEvent(self, e) -> None:  # noqa: N802
        super().paintEvent(e)
        if self.count() == 0 and self._empty:
            p = QPainter(self.viewport())
            p.setPen(QColor(MUTED))
            r = QRect(2, 8, self.viewport().width() - 6, self.viewport().height() - 8)
            p.drawText(r, int(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap), self._empty)
            p.end()

    # ------------------------------------------------------------------ 오른쪽 단추
    def _hot(self, i: int) -> bool:
        it = self.item(i)
        return i == self.hover_row or bool(it and it.isSelected())

    def _actions(self, row: Row, i: int) -> tuple[Action, ...]:
        return (row.hover_actions if self._hot(i) else ()) + row.actions

    def _slots(self, r: QRectF, row: Row, i: int) -> tuple[list[tuple[Action, QRectF]], QRectF | None, float]:
        """(단추와 자리들, 스위치 자리, 글이 끝나야 하는 오른쪽 끝)."""
        x = r.right() - 5
        cy = r.center().y()
        sw = None
        if row.switch is not None:
            sw = QRectF(x - 36, cy - 10, 34, 20)
            x -= 42
        out = []
        for a in reversed(self._actions(row, i)):
            out.append((a, QRectF(x - ACT, cy - ACT / 2, ACT, ACT)))
            x -= ACT
        return out, sw, x

    def paint_side(self, p: QPainter, r: QRectF, row: Row, i: int) -> float:
        slots, sw, x = self._slots(r, row, i)
        m = QPointF(self._mouse)
        for a, q in slots:
            over = i == self.hover_row and q.contains(m)
            if over:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 255, 255, 26))
                p.drawRoundedRect(q.adjusted(1, 1, -1, -1), 7, 7)
            c = "#e7e8ec" if over and a.color == "#9a9daa" else a.color
            p.drawPixmap(QPointF(q.center().x() - 8.5, q.center().y() - 8.5), icons.pixmap(a.icon, c, 17))
        if sw is not None:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(AMBER if row.switch else LINE2))
            p.drawRoundedRect(sw, 10, 10)
            p.setBrush(QColor("#ffffff"))
            p.drawEllipse(QRectF(sw.right() - 18 if row.switch else sw.left() + 2, sw.top() + 2, 16, 16))
        if row.right:
            p.setPen(QColor(MUTED))
            f = QFont(self.font())
            f.setPixelSize(12)
            p.setFont(f)
            w = QFontMetricsF(f).horizontalAdvance(row.right) + 4
            p.drawText(QRectF(x - w, r.top(), w, r.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                       row.right)
            x -= w + 4
        return x

    def action_at(self, pos: QPoint) -> tuple[int, Action] | None:
        it = self.itemAt(pos)
        if it is None:
            return None
        i = self.row(it)
        row = self.row_at(i)
        if row is None:
            return None
        r = QRectF(self.visualItemRect(it))
        if row.head:
            r = r.adjusted(0, 6, 0, 0)
        slots, sw, _x = self._slots(r, row, i)
        if sw is not None and sw.adjusted(-6, -8, 6, 8).contains(QPointF(pos)):
            return i, Action("switch", "", "누르면 끕니다" if row.switch else "누르면 켭니다")
        for a, q in slots:
            if q.contains(QPointF(pos)):
                return i, a
        return None

    def _press_ok(self, i: int, a: Action) -> bool:
        """막 나타난 단추를 (터치 화면 등에서) 모르고 누르지 않게: 잠깐 보인 뒤에만 눌린다."""
        row = self.row_at(i)
        if row is None or a not in row.hover_actions:
            return True
        it = self.item(i)
        return bool(it and it.isSelected()) or time.monotonic() - self._hover_since > 0.2

    # ------------------------------------------------------------------ 마우스
    def _set_hover(self, i: int) -> None:
        if i != self.hover_row:
            self.hover_row = i
            self._hover_since = time.monotonic()

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        self._mouse = e.position().toPoint()
        it = self.itemAt(self._mouse)
        self._set_hover(self.row(it) if it else -1)
        a = self.action_at(self._mouse) if it else None
        row = self.row_at(self.hover_row) if it else None
        hand = a is not None or bool(row and row.head and row.folded is not None)
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if hand else Qt.CursorShape.ArrowCursor)
        self.viewport().update()
        if self._press is None:                # 단추를 누른 채 움직이면 끌기로 보지 않는다
            super().mouseMoveEvent(e)

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._set_hover(-1)
        self._mouse = QPoint(-1, -1)
        self.viewport().update()
        super().leaveEvent(e)

    def wheelEvent(self, e) -> None:  # noqa: N802
        super().wheelEvent(e)
        it = self.itemAt(self._mouse) if self._mouse.x() >= 0 else None
        self._set_hover(self.row(it) if it else -1)
        self.viewport().update()

    def mousePressEvent(self, e) -> None:  # noqa: N802
        self._press = None
        if e.button() == Qt.MouseButton.LeftButton:
            pos = e.position().toPoint()
            hit = self.action_at(pos)
            if hit and self._press_ok(*hit):
                self._press = (hit[0], hit[1].key)
                e.accept()
                return
            it = self.itemAt(pos)
            row = self.row_at(self.row(it)) if it else None
            if row is not None and row.head:
                self._press = (self.row(it), "")
                e.accept()
                return
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e) -> None:  # noqa: N802
        pos = e.position().toPoint()
        it = self.itemAt(pos)
        row = self.row_at(self.row(it)) if it else None
        if self.action_at(pos) or (row is not None and row.head):
            self.mousePressEvent(e)            # 단추를 빠르게 두 번 눌러도 재생되지 않게
            return
        super().mouseDoubleClickEvent(e)

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        press, self._press = self._press, None
        if press is None:
            super().mouseReleaseEvent(e)
            return
        e.accept()
        i, key = press
        pos = e.position().toPoint()
        row = self.row_at(i)
        if row is None:
            return
        # 누르는 도중에 목록을 새로 채우면 Qt 가 지워진 항목을 건드릴 수 있어 한 박자 뒤에 알린다
        if key:
            hit = self.action_at(pos)
            if hit and hit[0] == i and hit[1].key == key:
                QTimer.singleShot(0, lambda k=key, n=i, d=row.payload: self.action_clicked.emit(k, n, d))
        elif self.itemAt(pos) is self.item(i):
            QTimer.singleShot(0, lambda d=row.payload: self.head_clicked.emit(d))

    def refill(self, fill: Callable[[], None]) -> None:
        """목록을 비우고 다시 채운다 (스크롤 자리는 지킴)."""
        y = self.verticalScrollBar().value()
        self.setUpdatesEnabled(False)
        try:
            self.clear()
            fill()
            self.doItemsLayout()
            self.verticalScrollBar().setValue(y)
        finally:
            self.setUpdatesEnabled(True)
