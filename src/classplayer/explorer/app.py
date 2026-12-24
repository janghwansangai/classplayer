"""통영상 탐색기 프로세스 시작점: `ClassPlayer --explorer <폴더> [--select <파일>] [--parent <pid>]`.

플레이어와 따로 도는 프로세스다. 탐색기가 바쁘거나(썸네일 수백 장) 문제가 생겨도 재생 중인 수업 영상은 영향이 없다.
- 하나만: 이미 켜진 탐색기가 있으면 요청을 넘기고 끝난다 (통로 ipc.explorer_name()).
- 닫으면 숨기고 프로세스는 남겨 둔다 → 다음에 폴더 버튼을 누르면 즉시 보인다.
- 플레이어가 꺼졌는데 탐색기가 숨어 있으면 스스로 끝난다. 보이는 중이면 그대로 둔다.
- 자가 점검: CLASSPLAYER_EXPLORER_SELFTEST=1 이면 폴더를 열고 썸네일·장면 넘김·Space 미리보기를 재서
  JSON 한 줄(EXPLORER_SELFTEST {...}) 을 출력하고 끝난다.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

T_START = time.perf_counter()


def _cache_root() -> Path:
    from PySide6.QtCore import QStandardPaths
    env = os.environ.get("CLASSPLAYER_EXPLORER_CACHE")
    if env:
        return Path(env)
    base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation) or \
        os.path.join(os.path.expanduser("~"), ".classplayer-cache")
    return Path(base) / "explorer"


def main(argv: list[str]) -> int:
    from classplayer import bootstrap, ipc
    from classplayer.explorer.core import parse_args
    from classplayer.player.vsync import swap_interval
    args = parse_args(argv)
    bootstrap.setup_library_paths()

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QIcon, QSurfaceFormat
    from PySide6.QtWidgets import QApplication

    fmt = QSurfaceFormat()                    # Space 미리보기(mpv)용 — 플레이어와 같은 설정
    fmt.setVersion(3, 3)
    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    fmt.setSwapInterval(swap_interval())
    QSurfaceFormat.setDefaultFormat(fmt)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    app = QApplication([sys.argv[0]])
    app.setApplicationName(bootstrap.APP_NAME)
    app.setOrganizationName("ClassPlayer")
    app.setApplicationDisplayName("통영상 탐색기")
    from classplayer.gc_guard import MainThreadGC
    MainThreadGC(app)
    app.setStyle("Fusion")
    from classplayer.ui.theme import QSS, apply_palette
    from classplayer.explorer.window import EXPLORER_QSS
    apply_palette(app)
    app.setStyleSheet(QSS + EXPLORER_QSS)

    selftest = os.environ.get("CLASSPLAYER_EXPLORER_SELFTEST")
    msg = {"show": args["folder"], "select": args["select"]}
    if not selftest and ipc.send_message(ipc.explorer_name(), msg, wait_ms=400):
        return 0                              # 이미 켜진 탐색기가 보여 준다
    icon_path = (bootstrap.bundled_dir() or Path(__file__).resolve().parent.parent) / "assets" / "icon.png"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    from classplayer.explorer.window import ExplorerWindow
    from classplayer.settings import Settings
    win = ExplorerWindow(Settings(), bootstrap.find_tool("ffmpeg"), bootstrap.find_tool("ffprobe"), _cache_root())
    server = None if selftest else _listen(win)
    win._server = server
    _watch_parent(app, win, args["parent"])
    win.present(args["folder"], args["select"])
    if selftest:
        win._selftest = SelfTest(app, win, selftest)   # 참조를 남겨야 타이머 연결이 살아 있다
    rc = app.exec()
    return rc


def _listen(win):
    """나중에 누른 '폴더' 버튼 요청을 받는다: {"show": 폴더, "select": 파일} / {"quit_if_hidden": true}."""
    from PySide6.QtNetwork import QLocalServer
    from classplayer import ipc
    name = ipc.explorer_name()
    server = QLocalServer(win)
    QLocalServer.removeServer(name)
    if not server.listen(name):
        print(f"[explorer] 통로를 열지 못함: {server.errorString()}", file=sys.stderr)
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
                m = json.loads(line.decode("utf-8"))
            except Exception:  # noqa: BLE001
                m = {}
            if m.get("quit_if_hidden"):
                if not win.isVisible():
                    win.quit_app()
            elif "show" in m or "select" in m:
                win.present(m.get("show") or "", m.get("select") or "")
            c.disconnectFromServer()

        c.readyRead.connect(on_read)
        c.disconnected.connect(c.deleteLater)

    server.newConnection.connect(on_conn)
    return server


def _watch_parent(app, win, pid: int) -> None:
    """플레이어가 끝났고 탐색기가 숨어 있으면 끝낸다 (보이지 않는 프로세스가 남지 않게)."""
    if not pid:
        return
    from PySide6.QtCore import QTimer
    from classplayer.explorer.winshell import ParentWatch
    pw = ParentWatch(pid)

    def check() -> None:
        if not win.isVisible() and not pw.alive():
            win.quit_app()

    t = QTimer(win)
    t.setInterval(4000)
    t.timeout.connect(check)
    t.start()
    win._parent_timer = t


# ====================================================================== 자가 점검 (CI · 측정)
class SelfTest:
    """폴더를 열고 시간을 잰다. 메인 스레드가 멈추는지는 10ms 타이머의 간격(가장 긴 틈)으로 본다.

    환경 변수: CLASSPLAYER_EXPLORER_SELFTEST=1, (선택) CLASSPLAYER_EXPLORER_SHOTS=<그림 저장 폴더>,
    CLASSPLAYER_EXPLORER_SCROLL=1 (끝까지 빠르게 스크롤), CLASSPLAYER_EXPLORER_WAIT=<최대 초, 기본 60>
    """

    def __init__(self, app, win, mode: str) -> None:
        from PySide6.QtCore import QElapsedTimer, Qt, QTimer
        self.app, self.win = app, win
        self.t0 = time.perf_counter()
        self.info: dict = {"startup_ms": round((self.t0 - T_START) * 1000), "platform": sys.platform}
        self.shots = os.environ.get("CLASSPLAYER_EXPLORER_SHOTS", "")
        self.scroll = bool(os.environ.get("CLASSPLAYER_EXPLORER_SCROLL"))
        self.max_wait = float(os.environ.get("CLASSPLAYER_EXPLORER_WAIT", "60"))
        self.gaps: list[float] = []
        self.big: list[tuple] = []           # 60ms 넘게 멈춘 때 (간격, 단계, 시각)
        self.gc_slow: list[tuple] = []       # 20ms 넘게 걸린 GC (세대, ms, 단계)
        import gc
        self._gc_t = 0.0

        def gc_cb(phase, info) -> None:
            if phase == "start":
                self._gc_t = time.perf_counter()
            else:
                ms = (time.perf_counter() - self._gc_t) * 1000
                if ms > 20:
                    self.gc_slow.append((info.get("generation"), round(ms), self.step))
        gc.callbacks.append(gc_cb)
        self._el = QElapsedTimer()
        self._el.start()
        self._last = 0
        hb = QTimer(win)
        hb.setTimerType(Qt.TimerType.PreciseTimer)
        hb.setInterval(10)
        hb.timeout.connect(self._beat)
        hb.start()
        self._hb = hb
        self.step = "list"
        self.step_t = time.perf_counter()
        self.poll = QTimer(win)
        self.poll.setInterval(20)
        self.poll.timeout.connect(self._tick)
        self.poll.start()
        self.e_video = None

    def _beat(self) -> None:
        now = self._el.elapsed()
        if self._last:
            gap = now - self._last
            self.gaps.append(gap)
            if gap > 60:
                self.big.append((gap, self.step, round(time.perf_counter() - self.t0, 2)))
        self._last = now

    def _visible_done(self) -> tuple[int, int]:
        m = self.win.model
        rows = list(self.win.view.visible_rows())
        files = [m.entries[r] for r in rows if not m.entries[r].is_dir]
        done = sum(1 for e in files if e.key in m.thumbs or e.key in m.failed or e.key in m.cloud_shown)
        return done, len(files)

    def _shot(self, name: str, widget=None) -> None:
        if not self.shots:
            return
        Path(self.shots).mkdir(parents=True, exist_ok=True)
        w = widget or self.win
        t = time.perf_counter()
        w.grab().save(str(Path(self.shots) / f"{name}.png"))   # 시험용 캡처(OpenGL 은 1초 가까이)는 멈춤 측정에서 뺀다
        self.info.setdefault("shot_ms", {})[name] = round((time.perf_counter() - t) * 1000)
        self._last = 0

    def _ms(self) -> int:
        return round((time.perf_counter() - self.step_t) * 1000)

    def _next(self, step: str) -> None:
        self.step = step
        self.step_t = time.perf_counter()

    def _tick(self) -> None:
        w = self.win
        m = w.model
        el = time.perf_counter() - self.t0
        if el > self.max_wait and self.step != "done":
            self.info["timeout_at"] = self.step
            self._finish(False)
            return
        if self.step == "list":
            if m.rowCount() or w.stack.currentIndex() == 1 and w.msg.text() != "불러오는 중…":
                self.info["list_ms"] = round(w.list_ms)
                self.info["items"] = m.rowCount()
                self.info["videos"] = sum(1 for e in m.entries if e.kind == "video")
                self.info["cloud"] = sum(1 for e in m.entries if e.cloud)
                cur = w._current_entry()
                self.info["selected_at_open"] = cur.name if cur is not None else ""
                self.info["folder"] = w._folder
                self._next("thumbs")
        elif self.step == "thumbs":
            done, total = self._visible_done()
            if done and "first_thumb_ms" not in self.info:
                self.info["first_thumb_ms"] = round((time.perf_counter() - self.t0) * 1000)
            if done >= total:
                self.info["visible"] = total
                self.info["visible_thumbs_ms"] = round((time.perf_counter() - self.t0) * 1000)
                self._shot("1_grid")
                vids = [i for i, e in enumerate(m.entries) if e.kind == "video" and not e.cloud]
                if not vids:
                    self._next("popup_wait")
                    self.info["strip"] = "건너뜀 (영상 없음)"
                    return
                self.e_video = m.entries[vids[0]]
                w._select_row(vids[0])
                w.view.scrollTo(m.index(vids[0]))
                self._next("strip")
        elif self.step == "strip":
            fr = m.frames.get(self.e_video.key) or {}
            if fr and "strip_first_ms" not in self.info:
                self.info["strip_first_ms"] = self._ms()
            order = self.info.setdefault("strip_order", [])
            order += [i for i in sorted(fr) if i not in order]
            if len(fr) >= 10 or (self._ms() > 15000):
                self.info["strip_frames"] = len(fr)
                self.info["strip_all_ms"] = self._ms()
                self._shot("2_strip")
                if self.scroll:
                    self._next("scroll")
                    self._scroll_y = 0
                else:
                    self._next("popup")
        elif self.step == "scroll":
            sb = w.view.verticalScrollBar()
            if sb.value() < sb.maximum():
                sb.setValue(min(sb.maximum(), sb.value() + w.view.viewport().height() // 2))  # 아주 빠른 스크롤
            else:
                self.info["scroll_ms"] = self._ms()
                self._next("scroll_settle")
        elif self.step == "scroll_settle":
            done, total = self._visible_done()
            if done >= total:
                self.info["bottom_thumbs_ms"] = self._ms()
                self._shot("3_bottom")
                w._select_row(m.index(m.rowCount() - 1).row())
                vids = [i for i, e in enumerate(m.entries) if e.kind == "video" and not e.cloud]
                self.e_video = m.entries[vids[0]] if vids else None
                if self.e_video is not None:
                    w._select_row(vids[0])
                    w.view.scrollTo(m.index(vids[0]))
                self._next("popup")
        elif self.step == "popup":
            if self.e_video is None:
                self._next("done_wait")
                return
            w.toggle_quicklook()
            self.info["popup_open_ms"] = self._ms()
            self._next("popup_wait")
        elif self.step == "popup_wait":
            p = w.ql.player
            if self._ms() > 4000:
                if p is not None:
                    info = {}
                    for k in ("time-pos", "hwdec-current", "video-codec", "video-params/w", "video-params/h",
                              "frame-drop-count"):
                        try:
                            info[k] = p.property(k)
                        except Exception:  # noqa: BLE001
                            info[k] = None
                    self.info["popup"] = info
                    self._shot("4_popup_view", p)
                    self._shot("4_popup", w.ql)
                w.ql.close_preview()
                self._next("popup2")
        elif self.step == "popup2":
            # 두 번째 Space (mpv 가 이미 있음): 다음 영상으로 열어 첫 화면까지 시간과 그동안의 멈춤을 잰다
            if self._ms() < 600:
                return
            m = w.model
            cur = w.view.currentIndex().row()
            nxt = next((i for i in range(cur + 1, m.rowCount()) if m.entries[i].kind == "video"
                        and not m.entries[i].cloud), None)
            if nxt is None or w.ql.player is None:
                self._next("done_wait")
                return
            w._select_row(nxt)
            self._gap_mark = len(self.gaps)
            w.toggle_quicklook()
            self.info["popup2_open_ms"] = self._ms() - 600
            self._next("popup2_wait")
        elif self.step == "popup2_wait":
            pos = w.ql.player.property("time-pos") if w.ql.player is not None else None
            if pos and "popup2_first_frame_ms" not in self.info:
                self.info["popup2_first_frame_ms"] = self._ms()
                g = self.gaps[self._gap_mark:]
                self.info["popup2_gap_max_ms"] = round(max(g)) if g else 0
            if self._ms() > 3000:
                if os.environ.get("CLASSPLAYER_EXPLORER_TEST_RENAME") and w.ql.isVisible() and w.ql.entry is not None:
                    self._rename_test(w.ql.entry.path)        # 미리보기가 그 파일을 재생하는 중에 바꾸기
                else:
                    w.ql.close_preview()
                self._next("done_wait")
        elif self.step == "done_wait":
            self._finish(True)

    def _rename_test(self, path: str) -> None:
        """이름 바꾸기 시험 (CI 임시 폴더 전용): 재생 중인 미리보기 파일을 자막과 함께 바꾸고 다시 되돌린다."""
        w = self.win
        folder, name = os.path.split(path)
        stem, ext = os.path.splitext(name)
        sub = os.path.join(folder, stem + ".ko.srt")
        Path(sub).write_text("1\n00:00:00,000 --> 00:00:01,000\n시험\n", encoding="utf-8")
        t = time.perf_counter()
        w.last_rename, w.last_warning = None, ""
        w._rename_file(path, "이름 바꾸기 시험 영상")            # 확장자 없이 → 원래 확장자를 붙여야 함
        r = {"ms": round((time.perf_counter() - t) * 1000), "warning": w.last_warning[:160]}
        new = os.path.join(folder, "이름 바꾸기 시험 영상" + ext)
        r["renamed"] = os.path.exists(new) and not os.path.exists(path)
        r["sub_moved"] = os.path.exists(os.path.join(folder, "이름 바꾸기 시험 영상.ko.srt"))
        r["selected"] = (w._current_entry().name if w._current_entry() else "")
        r["thumb_kept"] = any(e.name.startswith("이름 바꾸기 시험 영상") and e.key in w.model.thumbs
                              for e in w.model.entries)
        if r["renamed"]:
            w._rename_file(new, name)
            r["renamed_back"] = os.path.exists(path) and not os.path.exists(new)
            r["sub_back"] = os.path.exists(sub)
        from classplayer.explorer.core import check_new_name
        r["bad_names_blocked"] = all(bool(check_new_name(n)) for n in ("a:b.mp4", "con.mp4", " x.mp4", ""))
        self.info["rename"] = r
        self.rename_ok = bool(r["renamed"] and r.get("renamed_back") and r["sub_moved"] and r["bad_names_blocked"])

    def _finish(self, ok: bool) -> None:
        from classplayer.explorer import winshell
        self.step = "done"
        self.poll.stop()
        self._hb.stop()
        g = sorted(self.gaps)
        if g:
            self.info["ui_gap_max_ms"] = round(max(g))
            self.info["ui_gap_p99_ms"] = round(g[int(len(g) * 0.99) - 1])
            self.info["ui_gaps_over_100ms"] = sum(1 for x in g if x > 100)
            self.info["ui_gaps_over_50ms"] = sum(1 for x in g if x > 50)
            self.info["ui_big_gaps"] = sorted(self.big, reverse=True)[:8]
        self.info["gc_slow"] = self.gc_slow[:10]
        st = dict(self.win.engine.stats)
        gm = sorted(st.pop("gen_ms", []))
        if gm:
            st["gen_ms_median"] = gm[len(gm) // 2]
            st["gen_ms_max"] = gm[-1]
            st["gen_count"] = len(gm)
        self.info["engine"] = st
        self.info["shell_on"] = self.win.engine.use_shell
        self.info["shell_note"] = self.win.engine.shell_note
        self.info["workers"] = self.win.engine.n_workers
        self.info["mem_mb"] = round(winshell.memory_mb())
        self.info["ffmpeg"] = bool(self.win.engine.ffmpeg)
        if sys.platform.startswith("win"):
            self.info["shell_png"] = _shell_png_check()
        pos = (self.info.get("popup") or {}).get("time-pos") or 0
        ok = ok and self.info.get("items", 0) > 0 and (self.e_video is None or (
            self.info.get("strip_frames", 0) >= 1 and pos > 1))
        if os.environ.get("CLASSPLAYER_EXPLORER_TEST_RENAME") and "rename" in self.info:
            ok = ok and getattr(self, "rename_ok", False)
        self.info["ok"] = ok
        print("EXPLORER_SELFTEST " + json.dumps(self.info, ensure_ascii=True, default=str), flush=True)
        self.win.quit_app()
        self.app.exit(0 if ok else 1)


def _shell_png_check() -> dict:
    """윈도우 셸 썸네일 연결(ctypes COM)이 맞게 동작하는지 그림 파일로 확인 (서버 윈도우엔 영상 썸네일 기능이 없을 수 있음)."""
    import tempfile
    from PySide6.QtGui import QColor, QImage
    from classplayer.explorer import winshell
    p = os.path.join(tempfile.gettempdir(), "classplayer_shell_test.png")
    img = QImage(640, 360, QImage.Format.Format_RGB32)
    img.fill(QColor("#f59e0b"))
    img.save(p)
    try:
        res = winshell.shell_thumbnail_bgra(p, 256)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:120]}
    if res is None:
        return {"ok": False}
    raw, w, h, alpha = res
    mid = (h // 2 * w + w // 2) * 4
    return {"ok": True, "w": w, "h": h, "alpha": alpha, "bgra_mid": list(raw[mid:mid + 4])}
