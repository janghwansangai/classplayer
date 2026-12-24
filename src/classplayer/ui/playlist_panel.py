"""'재생목록' 창: 목록 고르기 → 처음부터 재생 → 영상 순서 (끌어서 바꾸기). 자주 안 쓰는 것은 ⋯ 메뉴."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QActionGroup, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QInputDialog, QMenu, QMessageBox,
                               QPushButton)

from classplayer.bootstrap import MEDIA_EXTENSIONS
from classplayer.library.library import clean_title
from classplayer.library.playlist import PlaylistItem, PlaylistStore
from classplayer.ui import icons
from classplayer.ui.now_playing import PLAYLIST_COLOR
from classplayer.ui.side import Action, PickerButton, Row, RowList, SidePanel, icon_button
from classplayer.ui.thumbs import ThumbService


class _OrderList(RowList):
    """끌어서 순서를 바꾸고, 파일이나 링크를 끌어다 놓으면 담는 목록."""

    dropped = Signal(list, int)   # [(target, title)], 넣을 자리 (-1 = 맨 끝)
    moved = Signal(int, int)      # 원래 자리, 새 자리

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDropIndicatorShown(True)

    def dragEnterEvent(self, e) -> None:  # noqa: N802
        if e.source() is self:
            super().dragEnterEvent(e)
        elif e.mimeData().hasUrls() or e.mimeData().hasText():
            e.acceptProposedAction()

    def dragMoveEvent(self, e) -> None:  # noqa: N802
        if e.source() is self:
            super().dragMoveEvent(e)       # 놓일 자리 선을 그린다
        e.acceptProposedAction()

    def dropEvent(self, e) -> None:  # noqa: N802
        if e.source() is self:
            src = self.currentRow()
            it = self.itemAt(e.position().toPoint())
            if it is None:
                dst = self.count() - 1
            else:
                r = self.visualItemRect(it)
                dst = self.row(it) + (1 if e.position().y() > r.center().y() else 0)
                if dst > src:
                    dst -= 1
            # Qt 가 원래 줄을 지우지 않게 '복사'로 끝낸다 (실제 옮기기는 목록 저장소가 한다)
            e.setDropAction(Qt.DropAction.CopyAction)
            e.accept()
            self.stop_drop_mark()
            if src >= 0 and dst != src:    # 끌기가 다 끝난 뒤에 목록을 다시 채운다
                QTimer.singleShot(0, lambda: self.moved.emit(src, dst))
            return
        md = e.mimeData()
        out = []
        if md.hasUrls():
            for u in md.urls():
                out.append((u.toLocalFile() if u.isLocalFile() else u.toString(), ""))
        elif md.hasText():
            out += [(t.strip(), "") for t in md.text().splitlines() if t.strip()]
        e.acceptProposedAction()
        if out:
            self.dropped.emit(out, -1)

    def stop_drop_mark(self) -> None:
        self.setState(QAbstractItemView.State.NoState)
        self.viewport().update()


class PlaylistPanel(SidePanel):
    play_requested = Signal(str, int)            # 목록 이름, 위치
    add_current_requested = Signal(str)          # 목록 이름
    download_links_requested = Signal(str)       # 목록 이름: 안의 유튜브 링크를 모두 받아 두기
    download_item_requested = Signal(str, str, str)   # 목록 이름, 링크, 제목
    reveal_requested = Signal(str)
    choose_requested = Signal()                  # '내 영상에서 고르기'
    current_changed = Signal(str)

    def __init__(self, store: PlaylistStore, thumbs: ThumbService, parent=None) -> None:
        super().__init__("재생목록", "수업 순서대로 담아 두면 다음 영상으로 이어서 재생합니다.", parent=parent)
        self.store = store
        self.thumbs = thumbs
        self._name = ""

        self.picker = PickerButton()
        self.picker.setToolTip("다른 재생목록 고르기 · 새 재생목록 만들기")
        self.picker.clicked.connect(lambda: self._popup(self.pick_menu(), self.picker, left=True))
        self.btn_more = icon_button("more", "목록 관리: 이름 바꾸기 · 복제 · 삭제 · 파일로 내보내기 · 가져오기")
        self.btn_more.clicked.connect(lambda: self._popup(self.more_menu(), self.btn_more))
        row1 = QHBoxLayout()
        row1.setSpacing(6)
        row1.addWidget(self.picker, 1)
        row1.addWidget(self.btn_more)

        self.btn_play_all = QPushButton(" 처음부터 재생")
        self.btn_play_all.setIcon(QIcon(icons.pixmap("play", "#1b1206", 16)))
        self.btn_play_all.setToolTip("고른 재생목록의 첫 영상부터 차례로 재생합니다 (끝나면 다음 영상으로 · N/P 로 넘기기)")
        self.btn_play_all.setObjectName("primary")
        self.btn_play_all.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_play_all.clicked.connect(self._play_all)
        self.repeat = icon_button("repeat", "목록 반복: 끝나면 처음부터 다시 (재생 막대의 반복 버튼·⌘T 와 같은 설정)", True)
        self.shuffle = icon_button("shuffle", "섞어서 재생: 목록 순서를 섞어서 재생합니다", True)
        self.repeat.setChecked(store.repeat)
        self.shuffle.setChecked(store.shuffle)
        self.repeat.toggled.connect(lambda on: store.set_options(repeat=on))
        self.shuffle.toggled.connect(lambda on: store.set_options(shuffle=on))
        row2 = QHBoxLayout()
        row2.setSpacing(6)
        row2.addWidget(self.btn_play_all, 1)
        row2.addWidget(self.repeat)
        row2.addWidget(self.shuffle)

        self.list = _OrderList()
        self.list.setToolTip("두 번 누르면 그 영상부터 재생 · 끌어서 순서 바꾸기 · 파일이나 유튜브 링크를 끌어다 놓으면 담기")
        self.list.set_empty("아직 담은 영상이 없습니다.\n\n‘내 영상’에서 ＋를 누르거나, 파일이나 유튜브 링크를 "
                            "여기로 끌어다 놓으세요.")
        self.list.itemActivated.connect(self._play_item)
        self.list.itemDoubleClicked.connect(self._play_item)
        self.list.dropped.connect(lambda items, _at: self._add_many(items))
        self.list.moved.connect(self._move_to)
        self.list.action_clicked.connect(self._on_action)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._item_menu)
        for keys, fn in (("Alt+Up", lambda: self._move(-1)), ("Alt+Down", lambda: self._move(1)),
                         ("Delete", self._remove), ("Backspace", self._remove)):
            QShortcut(QKeySequence(keys), self.list, fn, context=Qt.ShortcutContext.WidgetShortcut)

        self.btn_add = QPushButton(" 영상 담기")
        self.btn_add.setObjectName("outline")
        self.btn_add.setIcon(QIcon(icons.pixmap("plus", "#e7e8ec", 16)))
        self.btn_add.setToolTip("내 영상에서 고르기 · 지금 보는 영상 · 파일 · 유튜브 링크를 이 목록에 담습니다")
        self.btn_add.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_add.clicked.connect(lambda: self._popup(self.add_menu(), self.btn_add, left=True, above=True))

        self.body.addLayout(row1)
        self.body.addLayout(row2)
        self.body.addWidget(self.list, 1)
        self.body.addWidget(self.btn_add)

        store.changed.connect(self.refresh)
        store.position_changed.connect(lambda _n, _i: self.refresh())
        thumbs.ready.connect(self._on_thumb)
        self.refresh()

    # ------------------------------------------------------------------ 목록 고르기
    def current_name(self) -> str:
        return self._name

    def select_list(self, name: str) -> None:
        if name != self._name and self.store.get(name):
            self._name = name
            self.list.clear()              # 앞 목록에서 고른 줄·스크롤 자리를 물려받지 않게
            self.refresh()
            self.current_changed.emit(name)

    def reveal_playing(self) -> None:
        """재생 중인 목록을 고르고 그 줄로 스크롤."""
        if not self.store.active:
            return
        self.select_list(self.store.active)
        if 0 <= self.store.index < self.list.count():
            self.list.setCurrentRow(self.store.index)
            self.list.scrollToItem(self.list.item(self.store.index))

    def _items(self) -> list[PlaylistItem]:
        p = self.store.get(self._name)
        return p.items if p else []

    def refresh(self) -> None:
        old = self._name
        if not self.store.get(self._name):       # 지워졌거나 이름이 바뀜
            self._name = self.store.names()[0]
        items = self._items()
        self.picker.set_texts(self._name, f"영상 {len(items)}개")
        self.btn_play_all.setEnabled(bool(items))
        for b, on in ((self.repeat, self.store.repeat), (self.shuffle, self.store.shuffle)):
            b.blockSignals(True)
            b.setChecked(on)
            b.blockSignals(False)
        row = self.list.currentRow()
        self.list.refill(lambda: [self.list.add_row(self._row(i, it), it.target, it.target)
                                  for i, it in enumerate(items)])
        if old == self._name and 0 <= row < self.list.count():
            self.list.setCurrentRow(row)
        if old != self._name:
            self.current_changed.emit(self._name)

    def _row(self, i: int, it: PlaylistItem) -> Row:
        playing = self.store.active == self._name and self.store.index == i
        info = self.thumbs.info(it.target)
        color = ""
        if it.is_link:
            sub = "유튜브 · 인터넷 필요"
        elif info is not None and info.missing:
            sub, color = "파일을 찾을 수 없음", "#f87171"
        else:
            sub = ("소리 · " if info and info.audio else "") + Path(it.target).parent.name
        hover = [Action("up", "up", "위로 (Alt+↑)"), Action("down", "down", "아래로 (Alt+↓)"),
                 Action("remove", "close", "목록에서 빼기 (파일은 그대로)")]
        if it.is_link:
            hover.insert(0, Action("download", "download", "파일로 받아 두기 (인터넷 없이 재생)"))
        title = it.title or (it.label() if it.is_link else clean_title(Path(it.target).name))
        return Row(title, "재생 중" if playing else sub, num=str(i + 1), sub_color=color if not playing else "",
                   thumb=lambda t=it.target: self.thumbs.pixmap(t), hover_actions=tuple(hover), payload=it.target,
                   playing=PLAYLIST_COLOR if playing else "")

    def _on_thumb(self, target: str) -> None:
        for i, it in enumerate(self._items()):
            if it.target == target and i < self.list.count():
                self.list.set_row(self.list.item(i), self._row(i, it))

    # ------------------------------------------------------------------ 메뉴
    @staticmethod
    def _popup(m: QMenu, w, left: bool = False, above: bool = False) -> None:
        h = m.sizeHint()
        x = 0 if left else w.width() - h.width()
        m.popup(w.mapToGlobal(QPoint(x, -h.height() - 4 if above else w.height() + 4)))

    def _menu(self) -> QMenu:
        m = QMenu(self)
        m.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        return m

    def pick_menu(self) -> QMenu:
        m = self._menu()
        g = QActionGroup(m)
        for n in self.store.names():
            p = self.store.get(n)
            t = f"{n}   ({len(p.items) if p else 0})" + ("   재생 중" if self.store.active == n else "")
            a = m.addAction(t.replace("&", "&&"), lambda name=n: self.select_list(name))
            a.setCheckable(True)
            a.setChecked(n == self._name)
            g.addAction(a)
        m.addSeparator()
        m.addAction("새 재생목록…", self._new_list)
        return m

    def more_menu(self) -> QMenu:
        m = self._menu()
        m.addAction("새 재생목록…", self._new_list)
        m.addAction("이름 바꾸기…", self._rename_list)
        m.addAction("복제", self._dup_list)
        m.addSeparator()
        n = len(self.store.links(self._name))
        a = m.addAction(f"유튜브 링크 {n}개 모두 받아 두기" if n else "유튜브 링크 모두 받아 두기",
                        lambda: self.download_links_requested.emit(self._name))
        a.setEnabled(n > 0)
        m.addAction("파일로 내보내기…", self._export_list)
        m.addAction("파일에서 가져오기…", self._import_list)
        m.addSeparator()
        m.addAction("삭제…", self._delete_list)
        return m

    def add_menu(self) -> QMenu:
        m = self._menu()
        m.addAction("내 영상에서 고르기", self.choose_requested.emit)
        m.addAction("지금 보는 영상", lambda: self.add_current_requested.emit(self._name))
        m.addAction("파일…", self._add_files)
        m.addAction("유튜브 링크…", self._add_link)
        return m

    # ------------------------------------------------------------------ 목록 관리
    def _new_list(self) -> None:
        name, ok = QInputDialog.getText(self, "새 재생목록", "목록 이름", text=self.store.unique_name("새 목록"))
        if ok:
            self.select_list(self.store.create(name))

    def _play_all(self) -> None:
        if self._items():
            self.play_requested.emit(self._name, 0)

    def _dup_list(self) -> None:
        self.select_list(self.store.duplicate(self._name))

    def _export_list(self) -> None:
        name = self._name
        if not self._items():
            QMessageBox.information(self, "내보내기", "영상이 들어 있는 재생목록을 골라 주세요.")
            return
        safe = "".join(c for c in name if c not in '\\/:*?"<>|').strip() or "재생목록"
        path, _ = QFileDialog.getSaveFileName(self, "재생목록 내보내기", f"{safe}.m3u8", "재생목록 (*.m3u8 *.m3u)")
        if path:
            n = self.store.export_m3u(name, path)
            QMessageBox.information(self, "내보내기", f"영상 {n}개를 저장했습니다.\n{path}\n\n"
                                    "다른 컴퓨터에서는 '파일에서 가져오기'로 열 수 있습니다. "
                                    "파일 영상은 같은 위치에 있어야 재생됩니다.")

    def _import_list(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "재생목록 가져오기", "", "재생목록 (*.m3u8 *.m3u)")
        if not path:
            return
        try:
            name, n = self.store.import_m3u(path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "가져오기", f"읽지 못했습니다: {e}")
            return
        self.select_list(name)
        QMessageBox.information(self, "가져오기", f"'{name}' 재생목록으로 영상 {n}개를 가져왔습니다.")

    def _rename_list(self) -> None:
        old = self._name
        name, ok = QInputDialog.getText(self, "이름 바꾸기", "새 이름", text=old)
        if ok:
            self.select_list(self.store.rename(old, name))

    def _delete_list(self) -> None:
        name = self._name
        r = QMessageBox.question(self, "재생목록 삭제", f"'{name}' 목록을 지울까요? (영상 파일은 지워지지 않습니다)")
        if r == QMessageBox.StandardButton.Yes:
            self.store.delete(name)

    # ------------------------------------------------------------------ 영상
    def add_target(self, target: str, title: str = "", name: str | None = None) -> bool:
        return self.store.add(name or self._name, target, title)

    def _add_many(self, items: list) -> None:
        n = 0
        for target, title in items:
            if target.startswith(("http://", "https://")) or Path(target).suffix.lower() in MEDIA_EXTENSIONS:
                n += 1 if self.add_target(target, title) else 0
        if not n:
            QMessageBox.information(self, "재생목록", "영상·소리 파일이나 링크만 넣을 수 있습니다.")

    def _add_files(self) -> None:
        exts = " ".join(f"*{e}" for e in sorted(MEDIA_EXTENSIONS))
        paths, _ = QFileDialog.getOpenFileNames(self, "재생목록에 담을 파일", "", f"영상·소리 ({exts})")
        if paths:
            self._add_many([(p, "") for p in paths])

    def _add_link(self) -> None:
        url, ok = QInputDialog.getText(self, "링크 담기", "유튜브 등 영상 링크")
        if ok and url.strip():
            self._add_many([(url.strip(), "")])

    def _move(self, delta: int, row: int | None = None) -> None:
        row = self.list.currentRow() if row is None else row
        if row >= 0:
            self._move_to(row, row + delta)

    def _move_to(self, src: int, dst: int) -> None:
        if 0 <= dst < self.list.count():
            self.list.setCurrentRow(self.store.move_to(self._name, src, dst))

    def _remove(self, row: int | None = None) -> None:
        row = self.list.currentRow() if row is None else row
        if row >= 0:
            self.store.remove(self._name, row)

    def _on_action(self, key: str, i: int, _payload: object) -> None:
        items = self._items()
        if not 0 <= i < len(items):
            return
        if key == "up":
            self._move(-1, i)
        elif key == "down":
            self._move(1, i)
        elif key == "remove":
            self._remove(i)
        elif key == "download":
            self.download_item_requested.emit(self._name, items[i].target, items[i].title)

    def _play_item(self, item) -> None:
        self.play_requested.emit(self._name, self.list.row(item))

    def _item_menu(self, pos) -> None:
        it = self.list.itemAt(pos)
        items = self._items()
        if it is None or self.list.row(it) >= len(items):
            return
        i = self.list.row(it)
        self.list.setCurrentRow(i)
        t = items[i]
        m = self._menu()
        m.addAction("여기부터 재생", lambda: self.play_requested.emit(self._name, i))
        m.addSeparator()
        m.addAction("위로", lambda: self._move(-1, i)).setEnabled(i > 0)
        m.addAction("아래로", lambda: self._move(1, i)).setEnabled(i < len(items) - 1)
        m.addSeparator()
        if t.is_link:
            m.addAction("파일로 받아 두기", lambda: self._on_action("download", i, None))
        else:
            m.addAction("폴더에서 보기", lambda: self.reveal_requested.emit(t.target))
        m.addAction("목록에서 빼기", lambda: self._remove(i))
        m.popup(self.list.viewport().mapToGlobal(pos))
