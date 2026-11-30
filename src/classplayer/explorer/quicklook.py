"""Space 큰 미리보기 창 (맥 '훑어보기' 처럼). mpv 하나를 만들어 두고 파일만 바꿔 끼운다.

- 창은 탐색기 위에 떠 있고 키보드 초점을 빼앗지 않는다 → 탐색기에서 Space(닫기)·화살표(다른 파일)가 그대로 된다.
- 원래 화질로 재생 (하드웨어 디코딩, 플레이어와 같은 설정). 드라이브에만 있는 파일은 재생하지 않고 안내만
  (플레이어가 드라이브 영상을 재생 중일 때 둘이 함께 받으면 수업 영상이 끊길 수 있어서).
- 탐색기가 뒤로 가면(다른 프로그램을 누름) 소리가 겹치지 않게 멈추고 닫는다.
"""
from __future__ import annotations

import sys
import threading

from PySide6.QtCore import QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QSlider, QStackedWidget, QToolButton, QVBoxLayout,
                               QWidget)

from classplayer.bootstrap import keys
from classplayer.explorer.core import Entry, fmt_duration
from classplayer.ui import icons


class QuickLook(QWidget):
    open_player = Signal(str)          # 플레이어에서 재생
    nav = Signal(int)                  # -1 이전 / +1 다음 파일 (탐색기 목록에서)
    closed = Signal()

    def __init__(self, owner: QWidget, settings) -> None:
        super().__init__(owner, Qt.WindowType.Tool)
        self.settings = settings
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setObjectName("quicklook")
        self.setStyleSheet("QWidget#quicklook { background: #0b0c0e; }"
                           "QLabel#qlmsg { color: #c3c5cd; font-size: 15px; }"
                           "QLabel#qltime { color: #c3c5cd; font-size: 12px; }")
        self.setMinimumSize(480, 300)
        self.entry: Entry | None = None
        self.player = None                 # MpvWidget (처음 필요할 때 만든다)
        self._dur = 0.0
        self._seeking = False
        self._video_size = (0, 0)

        self.stack = QStackedWidget()
        self.msg = QLabel()
        self.msg.setObjectName("qlmsg")
        self.msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.msg.setWordWrap(True)
        self.placeholder = QWidget()
        self.stack.addWidget(self.placeholder)      # 0: mpv 자리 (만들면 바꿔 끼움)
        self.stack.addWidget(self.msg)              # 1: 안내 글

        self.btn_play = QToolButton()
        self.btn_play.setIcon(icons.icon("pause"))
        self.btn_play.setToolTip("재생/일시정지 (영상 누르기)")
        self.btn_play.clicked.connect(self.toggle_pause)
        self.time = QLabel("0:00 / 0:00")
        self.time.setObjectName("qltime")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.setToolTip(keys("끌어서 이동 · ⇧← / ⇧→ 10초"))
        self.slider.sliderPressed.connect(self._seek_start)
        self.slider.sliderReleased.connect(self._seek_end)
        self.slider.sliderMoved.connect(self._seek_move)
        self.btn_mute = QToolButton()
        self.btn_mute.setCheckable(True)
        self.btn_mute.setToolTip("소리 끄기/켜기 (M)")
        self.btn_mute.toggled.connect(self.set_mute)
        self.btn_open = QPushButton("플레이어에서 재생")
        self.btn_open.setObjectName("primary")
        self.btn_open.setIcon(icons.icon("play", "#1b1206"))
        self.btn_open.setToolTip("이 영상을 ClassPlayer 플레이어에서 재생 (Enter)")
        self.btn_open.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_open.clicked.connect(self._open_player)
        self.btn_close = QPushButton("닫기")
        self.btn_close.setToolTip("미리보기 닫기 (Space · Esc)")
        self.btn_close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_close.clicked.connect(self.close_preview)
        for b in (self.btn_play, self.btn_mute):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setIconSize(QSize(20, 20))
        bar = QHBoxLayout()
        bar.setContentsMargins(12, 8, 12, 10)
        bar.setSpacing(10)
        bar.addWidget(self.btn_play)
        bar.addWidget(self.time)
        bar.addWidget(self.slider, 1)
        bar.addWidget(self.btn_mute)
        bar.addWidget(self.btn_open)
        bar.addWidget(self.btn_close)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(self.stack, 1)
        v.addLayout(bar)
        self._muted = self.settings.q.value("explorer/mute", False, type=bool)
        self.btn_mute.setChecked(self._muted)
        self._update_mute_icon()

    # ------------------------------------------------------------------ mpv
    _imported = Signal()

    def preload(self) -> None:
        """mpv·OpenGL 모듈 불러오기(맥 약 0.2초)는 작업 스레드에서, 만들기(약 0.02초)만 메인 스레드에서.
        탐색기를 띄우고 잠시 뒤 부른다 → 첫 Space 가 바로 열린다."""
        if self.player is not None or getattr(self, "_preloading", False):
            return
        self._preloading = True
        self._imported.connect(self._after_import)

        def work() -> None:
            try:
                import classplayer.player.mpv_widget  # noqa: F401
            except Exception as e:  # noqa: BLE001
                print(f"[explorer] mpv 불러오기 실패: {e}", file=sys.stderr)
            self._imported.emit()
        threading.Thread(target=work, name="cp-mpv-import", daemon=True).start()

    def _after_import(self) -> None:
        if self.player is None:
            self.ensure_player()

    def _stop(self) -> None:
        """재생 멈춤. 동기 'stop' 은 영상 출력 정리를 기다리느라 화면 스레드가 1초 넘게 멈춰서(맥 실측 1.1초)
        비동기로 보낸다."""
        if self.player is None:
            return
        try:
            self.player.mpv.command_async("stop")
        except Exception:  # noqa: BLE001
            pass

    def ensure_player(self) -> bool:
        """mpv 를 처음 한 번 만든다 (탐색기를 띄우고 잠시 뒤 미리 만들어 Space 가 바로 되게)."""
        if self.player is not None:
            return True
        try:
            from classplayer.player.mpv_widget import MpvWidget
            w = MpvWidget(self, hwdec_mode=self.settings.hwdec_mode, display_sync=False)
        except Exception as e:  # noqa: BLE001
            self.msg.setText(f"미리보기 재생 엔진을 시작하지 못했습니다\n{e}")
            return False
        m = w.mpv
        for k, val in (("demuxer-max-bytes", "64MiB"), ("demuxer-max-back-bytes", "16MiB"), ("ytdl", "no"),
                       ("volume", int(self.settings.q.value("explorer/volume", 80))), ("mute", self._muted)):
            try:
                m[k] = val
            except Exception:  # noqa: BLE001
                pass
        w.position_changed.connect(self._on_pos)
        w.duration_changed.connect(self._on_dur)
        w.pause_changed.connect(self._on_pause)
        w.video_size_changed.connect(self._on_video_size)
        w.load_failed.connect(self._on_failed)
        w.clicked.connect(self.toggle_pause)
        w.setMinimumSize(320, 180)
        self.stack.removeWidget(self.placeholder)
        self.placeholder.deleteLater()
        self.stack.insertWidget(0, w)
        self.player = w
        return True

    # ------------------------------------------------------------------ 보이기 / 닫기
    def show_entry(self, e: Entry, anchor: QWidget | None = None) -> None:
        self.entry = e
        self.setWindowTitle(f"미리보기 — {e.name}")
        if not self.isVisible():
            self._place(anchor)
            self.show()
            self.raise_()
        if e.is_dir:
            self._message("폴더입니다 — Enter 로 열기")
            return
        if e.cloud:
            self._message("드라이브에만 있는 파일입니다.\n\n미리보기로 받으면 재생 중인 수업 영상이 끊길 수 있어\n"
                          "여기서는 재생하지 않습니다. Enter 를 누르면 플레이어에서 엽니다.")
            return
        if not self.ensure_player():
            self.stack.setCurrentIndex(1)
            return
        self.stack.setCurrentIndex(0)
        self._controls(True)
        self._dur = 0.0
        self.slider.setValue(0)
        self.time.setText("0:00 / …")
        self.player.play(e.path)
        try:
            self.player.mpv["pause"] = False
        except Exception:  # noqa: BLE001
            pass

    def _message(self, text: str) -> None:
        self._stop()
        self.msg.setText(text)
        self.stack.setCurrentIndex(1)
        self._controls(False)

    def _controls(self, on: bool) -> None:
        """안내 글을 보일 때는 재생 조작을 끈다."""
        for w in (self.btn_play, self.slider, self.btn_mute):
            w.setEnabled(on)
        if not on:
            self.time.setText("")

    def _place(self, anchor: QWidget | None) -> None:
        """화면의 70% 크기로, 탐색기 창 가운데에."""
        scr = (anchor.screen() if anchor is not None else None) or self.screen()
        ag = scr.availableGeometry()
        w, h = int(ag.width() * 0.68), int(ag.height() * 0.72)
        vw, vh = self._video_size
        if vw > 0 and vh > 0:
            w, h = self._fit_box(vw, vh, w, h)
        c = anchor.frameGeometry().center() if anchor is not None else ag.center()
        r = QRect(0, 0, w, h)
        r.moveCenter(c)
        r = r.intersected(ag) if not ag.contains(r) else r
        self.setGeometry(r)

    @staticmethod
    def _fit_box(vw: int, vh: int, maxw: int, maxh: int) -> tuple[int, int]:
        bar = 52
        scale = min(maxw / vw, (maxh - bar) / vh)
        return max(480, int(vw * scale)), max(300, int(vh * scale) + bar)

    def close_preview(self) -> None:
        self._stop()
        if self.isVisible():
            self.hide()
            self.closed.emit()

    def closeEvent(self, e) -> None:  # noqa: N802
        e.ignore()
        self.close_preview()

    def shutdown(self) -> None:
        if self.player is not None:
            try:
                self.player.shutdown()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ 조작
    def toggle_pause(self) -> None:
        if self.player is not None and self.stack.currentIndex() == 0:
            self.player.toggle_pause()

    def set_mute(self, on: bool) -> None:
        self._muted = bool(on)
        self.settings.q.setValue("explorer/mute", self._muted)
        if self.player is not None:
            try:
                self.player.mpv["mute"] = self._muted
            except Exception:  # noqa: BLE001
                pass
        self._update_mute_icon()

    def _update_mute_icon(self) -> None:
        self.btn_mute.setIcon(icons.icon("mute" if self._muted else "volume"))

    def seek(self, secs: float) -> None:
        if self.player is not None and self.stack.currentIndex() == 0:
            self.player.seek_relative(secs)

    def _open_player(self) -> None:
        if self.entry is not None:
            self.open_player.emit(self.entry.path)

    def _seek_start(self) -> None:
        self._seeking = True

    def _seek_move(self, v: int) -> None:
        if self.player is not None and self._dur > 0:
            self.player.seek_absolute(self._dur * v / 1000, exact=False)

    def _seek_end(self) -> None:
        self._seeking = False
        if self.player is not None and self._dur > 0:
            self.player.seek_absolute(self._dur * self.slider.value() / 1000, exact=True)

    def _on_pos(self, t: float) -> None:
        if self._dur > 0 and not self._seeking:
            self.slider.blockSignals(True)
            self.slider.setValue(int(1000 * t / self._dur))
            self.slider.blockSignals(False)
        self.time.setText(f"{fmt_duration(t) or '0:00'} / {fmt_duration(self._dur) or '…'}")

    def _on_dur(self, d: float) -> None:
        self._dur = float(d or 0)

    def _on_pause(self, paused: bool) -> None:
        self.btn_play.setIcon(icons.icon("play" if paused else "pause"))

    def _on_video_size(self, w: int, h: int) -> None:
        if w <= 0 or h <= 0:
            return
        old = self._video_size
        self._video_size = (w, h)
        if not self.isVisible():
            return
        if old[0] and old[1] and abs(old[0] / old[1] - w / h) < 0.02:
            return                                   # 비율이 같으면 창 크기를 그대로 (깜빡임 없게)
        ag = self.screen().availableGeometry()
        nw, nh = self._fit_box(w, h, int(ag.width() * 0.75), int(ag.height() * 0.8))
        c = self.frameGeometry().center()
        r = QRect(0, 0, nw, nh)
        r.moveCenter(c)
        QTimer.singleShot(0, lambda: self.setGeometry(r))

    def _on_failed(self, _err: int) -> None:
        self.msg.setText("이 파일은 미리보기로 열 수 없습니다.\nEnter 를 눌러 플레이어에서 열어 보세요.")
        self.stack.setCurrentIndex(1)
        self._controls(False)

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        """미리보기 창을 눌러 초점이 여기 있을 때도 탐색기와 같은 키."""
        k = e.key()
        shift = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if k in (Qt.Key.Key_Space, Qt.Key.Key_Escape):
            self.close_preview()
        elif k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._open_player()
        elif k in (Qt.Key.Key_Left, Qt.Key.Key_Up) and not shift:
            self.nav.emit(-1)
        elif k in (Qt.Key.Key_Right, Qt.Key.Key_Down) and not shift:
            self.nav.emit(1)
        elif k == Qt.Key.Key_Left and shift:
            self.seek(-10)
        elif k == Qt.Key.Key_Right and shift:
            self.seek(10)
        elif k == Qt.Key.Key_M:
            self.btn_mute.toggle()
        elif k == Qt.Key.Key_K:
            self.toggle_pause()
        else:
            super().keyPressEvent(e)
