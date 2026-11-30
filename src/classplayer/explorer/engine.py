"""썸네일·장면 그림 만들기 (작업 스레드). 화면(메인 스레드)은 절대 기다리지 않는다.

- 불러오기 스레드 1개: 디스크 캐시에 있으면 바로 읽어 보낸다 (지나간 폴더는 즉시).
- 만들기 스레드 2~3개: 셸 썸네일(윈도우) → ffmpeg 저화질 키프레임. 낮은 우선순위, 시간 제한.
- 우선순위: 마우스 올린/고른 영상의 장면 넘김 > 화면에 보이는 썸네일 > 길이(ffprobe).
- 화면이 바뀌면 큐를 통째로 바꾼다(스크롤로 지나간 일은 버림). 미리보기 대상이 바뀌면 돌던 ffmpeg 를 끈다.
- 결과는 신호로 보낸다. 받는 쪽은 반드시 QObject 메서드여야 메인 스레드에서 실행된다 (lambda 금지).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QImage

from classplayer.explorer import winshell
from classplayer.explorer.core import (STRIP_FRAMES, THUMB_PX, Entry, frame_cmd, parse_probe, probe_cmd, strip_times,
                                       thumb_time)

IS_WIN = sys.platform.startswith("win")
_WIN_FLAGS = 0x00004000 | 0x08000000      # BELOW_NORMAL_PRIORITY_CLASS | CREATE_NO_WINDOW
FAIL_RETRY = 3600                         # 만들기 실패한 파일은 1시간 뒤 다시 시도
CACHE_MAX = 600 << 20                     # 디스크 캐시 600MB 넘으면 오래된 것부터 지움


class ThumbEngine(QObject):
    thumb_ready = Signal(str, QImage, object)     # 키, 그림(없으면 빈 그림 → 아이콘), 정보 dict
    meta_ready = Signal(str, object)              # 키, 정보 dict (길이·해상도)
    frame_ready = Signal(str, int, QImage)        # 키, 장면 번호, 그림(실패면 빈 그림)

    def __init__(self, ffmpeg: str | None, ffprobe: str | None, root: Path, use_shell: bool = IS_WIN,
                 workers: int | None = None, parent=None) -> None:
        super().__init__(parent)
        self.ffmpeg, self.ffprobe = ffmpeg, ffprobe
        self.root = Path(root)
        (self.root / "t").mkdir(parents=True, exist_ok=True)
        (self.root / "p").mkdir(parents=True, exist_ok=True)
        self.use_shell = bool(use_shell and IS_WIN and not os.environ.get("CLASSPLAYER_EXPLORER_NO_SHELL"))
        self.shell_note = ""
        guard = self.root / "shell_guard"
        if self.use_shell and guard.exists():
            # 지난번 셸 썸네일을 처음 부르다 프로그램이 죽었다 → 이 PC 에선 셸을 쓰지 않는다
            self.use_shell = False
            self.shell_note = "지난번 셸 썸네일에서 멈춰 ffmpeg 만 씀"
        self._shell_calls = 0
        self._shell_ok = 0
        self._shell_lock = threading.Lock()
        cpus = os.cpu_count() or 2
        self.n_workers = workers or (3 if cpus >= 4 else 2)
        self._cv = threading.Condition()
        self._stop = False
        self._load_q: list[Entry] = []
        self._gen_q: list[Entry] = []
        self._info_q: list[Entry] = []
        self._inflight: set[str] = set()
        self._thumb_running = 0
        self._info_running = 0
        # 장면 넘김 미리보기
        self._pv: Entry | None = None
        self._pv_tok = 0
        self._pv_dur: float | None = None
        self._pv_probing = False
        self._pv_todo: list[int] = []
        self._pv_running = 0
        self._procs: dict[int, tuple[int, subprocess.Popen]] = {}
        self.stats = {"cache": 0, "shell": 0, "shell_fail": 0, "ffmpeg": 0, "fail": 0, "cloud": 0,
                      "frames": 0, "frames_cached": 0, "frames_exact": 0, "probe": 0, "gen_ms": []}
        self._threads = [threading.Thread(target=self._loader, name="cp-thumb-load", daemon=True)]
        self._threads += [threading.Thread(target=self._worker, name=f"cp-thumb-{i}", daemon=True)
                          for i in range(self.n_workers)]
        for t in self._threads:
            t.start()

    # ------------------------------------------------------------------ 메인 스레드에서 부르는 것
    def request(self, need_thumb: list[Entry], need_meta: list[Entry] = ()) -> None:
        """지금 화면에 보이는(+곧 보일) 것만 남기고 큐를 바꾼다. 화면 순서대로."""
        with self._cv:
            keys = {e.key for e in need_thumb}
            self._load_q = [e for e in need_thumb if e.key not in self._inflight]
            self._gen_q = [e for e in self._gen_q if e.key in keys]
            self._info_q = [e for e in need_meta if not e.cloud]
            self._cv.notify_all()

    def clear(self) -> None:
        """다른 폴더로: 남은 일을 모두 버린다 (돌고 있는 썸네일 하나씩은 끝까지 → 캐시에 남음)."""
        with self._cv:
            self._load_q.clear()
            self._gen_q.clear()
            self._info_q.clear()

    def set_preview(self, e: Entry | None, duration: float | None = None, have: set[int] = frozenset()) -> None:
        """장면 넘김 대상 바꾸기. have: 이미 메모리에 있는 장면 번호 (다시 만들지 않음)."""
        with self._cv:
            if e is not None and self._pv is not None and e.key == self._pv.key:
                return
            self._pv_tok += 1
            tok = self._pv_tok
            self._pv = e if (e is not None and not e.cloud and e.kind == "video") else None
            self._pv_dur = duration if duration and duration > 0 else None
            self._pv_probing = False
            self._pv_todo = [i for i in range(STRIP_FRAMES) if i not in have] if self._pv else []
            old = [p for t, p in self._procs.values() if t != tok]
            self._cv.notify_all()
        for p in old:                       # 지나간 영상의 장면 만들기는 바로 멈춘다 (CPU 를 새 영상에)
            try:
                p.kill()
            except OSError:
                pass

    def shutdown(self) -> None:
        with self._cv:
            self._stop = True
            procs = [p for _t, p in self._procs.values()]
            self._cv.notify_all()
        for p in procs:
            try:
                p.kill()
            except OSError:
                pass

    def busy(self) -> bool:
        with self._cv:
            return bool(self._load_q or self._gen_q or self._inflight or self._pv_todo or self._pv_running)

    # ------------------------------------------------------------------ 캐시 경로
    def thumb_path(self, key: str) -> Path:
        return self.root / "t" / key[:2] / f"{key}.jpg"

    def meta_path(self, key: str) -> Path:
        return self.root / "t" / key[:2] / f"{key}.json"

    def frame_path(self, key: str, idx: int) -> Path:
        return self.root / "p" / key[:2] / key / f"{idx:02d}.jpg"

    def read_meta(self, key: str) -> dict:
        try:
            return json.loads(self.meta_path(key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def write_meta(self, key: str, meta: dict) -> None:
        p = self.meta_path(key)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(f".{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(meta), encoding="utf-8")
            os.replace(tmp, p)
        except OSError:
            pass

    # ------------------------------------------------------------------ 불러오기 스레드
    def _loader(self) -> None:
        while True:
            with self._cv:
                while not self._load_q and not self._stop:
                    self._cv.wait(1.0)
                if self._stop:
                    return
                e = self._load_q.pop(0)
            try:
                self._load_one(e)
            except Exception as ex:  # noqa: BLE001  (한 파일 문제로 스레드가 죽지 않게)
                print(f"[explorer] 불러오기 오류 {e.name}: {ex}", file=sys.stderr)

    def _load_one(self, e: Entry) -> None:
        meta = self.read_meta(e.key)
        jpg = self.thumb_path(e.key)
        if jpg.exists():
            img = QImage(str(jpg))
            if not img.isNull():
                self.stats["cache"] += 1
                self.thumb_ready.emit(e.key, img, meta)
                return
        if meta.get("fail") and time.time() - float(meta.get("t", 0)) < FAIL_RETRY:
            self.thumb_ready.emit(e.key, QImage(), meta)
            return
        if e.cloud and not self.use_shell:
            self.stats["cloud"] += 1
            self.thumb_ready.emit(e.key, QImage(), {"cloud": True})
            return
        with self._cv:
            if e.key not in self._inflight and all(x.key != e.key for x in self._gen_q):
                self._gen_q.append(e)
                self._cv.notify_all()

    # ------------------------------------------------------------------ 만들기 스레드
    def _next_job(self):
        cap_thumb = max(1, self.n_workers - 1) if self._pv is not None else self.n_workers
        pv = self._pv
        if pv is not None:
            if self._pv_dur is None and not self._pv_probing:
                self._pv_probing = True
                return ("pprobe", pv, self._pv_tok)
            if self._pv_dur is not None and self._pv_todo:
                idx = self._pv_todo.pop(0)
                self._pv_running += 1
                return ("frame", pv, self._pv_tok, idx, self._pv_dur)
        if self._gen_q and self._thumb_running < cap_thumb:
            e = self._gen_q.pop(0)
            self._inflight.add(e.key)
            self._thumb_running += 1
            return ("thumb", e)
        if self._info_q and self._info_running < 1 and not self._gen_q:
            e = self._info_q.pop(0)
            self._info_running += 1
            return ("info", e)
        return None

    def _worker(self) -> None:
        while True:
            with self._cv:
                job = None
                while not self._stop:
                    job = self._next_job()
                    if job is not None:
                        break
                    self._cv.wait(1.0)
                if self._stop:
                    return
            kind = job[0]
            try:
                if kind == "thumb":
                    self._do_thumb(job[1])
                elif kind == "frame":
                    self._do_frame(job[1], job[2], job[3], job[4])
                elif kind == "pprobe":
                    self._do_preview_probe(job[1], job[2])
                elif kind == "info":
                    self._do_info(job[1])
            except Exception as ex:  # noqa: BLE001
                print(f"[explorer] 작업 오류 {kind} {job[1].name}: {ex}", file=sys.stderr)
            finally:
                with self._cv:
                    if kind == "thumb":
                        self._thumb_running -= 1
                        self._inflight.discard(job[1].key)
                    elif kind == "frame":
                        self._pv_running -= 1
                    elif kind == "info":
                        self._info_running -= 1
                    self._cv.notify_all()

    def _run(self, cmd: list[str], timeout: float, tok: int | None = None) -> tuple[int, bytes]:
        """외부 프로그램을 낮은 우선순위로 (재생 중인 플레이어가 먼저). tok 이 있으면 미리보기가 바뀔 때 끈다."""
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                 creationflags=_WIN_FLAGS if IS_WIN else 0)
        except OSError:
            return -1, b""
        if not IS_WIN:
            try:
                os.setpriority(os.PRIO_PROCESS, p.pid, 10)
            except (OSError, AttributeError):
                pass
        if tok is not None:
            with self._cv:
                if tok != self._pv_tok:           # 그사이 대상이 바뀜
                    p.kill()
                self._procs[id(p)] = (tok, p)
        try:
            out, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            out, _ = p.communicate()
        finally:
            if tok is not None:
                with self._cv:
                    self._procs.pop(id(p), None)
        return p.returncode, out or b""

    def _probe(self, e: Entry) -> dict:
        if not self.ffprobe:
            return {}
        rc, out = self._run(probe_cmd(self.ffprobe, e.path), timeout=15)
        self.stats["probe"] += 1
        return parse_probe(out.decode("utf-8", "replace")) if rc == 0 else {}

    def _grab(self, path: str, t: float, out: Path, fast: bool = True, tok: int | None = None,
              timeout: float = 20) -> bool:
        if not self.ffmpeg:
            return False
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.stem + f".{threading.get_ident()}.tmp.jpg")
        rc, _ = self._run(frame_cmd(self.ffmpeg, path, t, str(tmp), THUMB_PX, fast), timeout=timeout, tok=tok)
        try:
            if rc == 0 and tmp.exists() and tmp.stat().st_size > 0:
                os.replace(tmp, out)
                return True
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False

    def _shell(self, e: Entry) -> QImage | None:
        guard = self.root / "shell_guard"
        first = False
        with self._shell_lock:
            if not self.use_shell:
                return None
            first = self._shell_calls < 3
            self._shell_calls += 1
        if first:
            # 처음 몇 번은 차례로 부르고 그동안 '부르는 중' 표시를 남긴다 (여기서 죽으면 다음 실행부터 셸을 안 씀)
            with self._shell_lock:
                guard.touch()
                try:
                    res = winshell.shell_thumbnail_bgra(e.path, THUMB_PX, cache_only=e.cloud)
                finally:
                    guard.unlink(missing_ok=True)
        else:
            res = winshell.shell_thumbnail_bgra(e.path, THUMB_PX, cache_only=e.cloud)
        if res is None:
            self.stats["shell_fail"] += 1
            if self._shell_ok == 0 and self.stats["shell_fail"] >= 12:
                self.use_shell = False          # 이 PC 는 셸 썸네일이 안 나온다 → ffmpeg 만
                self.shell_note = "셸 썸네일이 나오지 않아 ffmpeg 만 씀"
            return None
        raw, w, h, alpha = res
        fmt = QImage.Format.Format_ARGB32_Premultiplied if alpha else QImage.Format.Format_RGB32
        img = QImage(raw, w, h, w * 4, fmt).copy()
        if img.isNull():
            return None
        if alpha:                                 # 투명한 가장자리는 검게 (JPG 저장)
            bg = QImage(img.size(), QImage.Format.Format_RGB32)
            bg.fill(Qt.GlobalColor.black)
            from PySide6.QtGui import QPainter
            p = QPainter(bg)
            p.drawImage(0, 0, img)
            p.end()
            img = bg
        if max(w, h) > THUMB_PX:
            img = img.scaled(THUMB_PX, THUMB_PX, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        self._shell_ok += 1
        self.stats["shell"] += 1
        return img

    def _do_thumb(self, e: Entry) -> None:
        t0 = time.perf_counter()
        meta = self.read_meta(e.key)
        jpg = self.thumb_path(e.key)
        img: QImage | None = None
        if self.use_shell:
            img = self._shell(e)
            if img is not None:
                jpg.parent.mkdir(parents=True, exist_ok=True)
                img.save(str(jpg), "JPG", 85)
                meta["src"] = "shell"
        if img is None and e.cloud:
            self.stats["cloud"] += 1
            self.thumb_ready.emit(e.key, QImage(), {"cloud": True})
            return
        if img is None:
            if "dur" not in meta:
                meta.update(self._probe(e))
            dur = float(meta.get("dur") or 0)
            ok = False
            if e.kind == "video" or meta.get("w"):
                ok = self._grab(e.path, thumb_time(dur) if e.kind == "video" else 0.0, jpg)
                if not ok:
                    ok = self._grab(e.path, 0.0, jpg, fast=False)
            if ok:
                img = QImage(str(jpg))
                meta["src"] = "ffmpeg"
                self.stats["ffmpeg"] += 1
        if img is None or img.isNull():
            meta.update(fail=1, t=time.time())
            self.stats["fail"] += 1
            img = QImage()
        else:
            meta.pop("fail", None)
        self.write_meta(e.key, meta)
        self.stats["gen_ms"].append(round((time.perf_counter() - t0) * 1000))
        self.thumb_ready.emit(e.key, img, meta)
        if "dur" not in meta and not e.cloud:
            with self._cv:
                self._info_q.append(e)
                self._cv.notify_all()

    def _do_info(self, e: Entry) -> None:
        meta = self.read_meta(e.key)
        if "dur" in meta:
            self.meta_ready.emit(e.key, meta)
            return
        meta.update(self._probe(e))
        if "dur" in meta:
            self.write_meta(e.key, meta)
            self.meta_ready.emit(e.key, meta)

    def _do_preview_probe(self, e: Entry, tok: int) -> None:
        meta = self.read_meta(e.key)
        if "dur" not in meta:
            meta.update(self._probe(e))
            if "dur" in meta:
                self.write_meta(e.key, meta)
                self.meta_ready.emit(e.key, meta)
        with self._cv:
            if tok != self._pv_tok:
                return
            dur = float(meta.get("dur") or 0)
            if dur > 0:
                self._pv_dur = dur
            else:
                self._pv_todo = []              # 길이를 모르는 영상: 장면 넘김 없이 썸네일만
            self._cv.notify_all()

    def _do_frame(self, e: Entry, tok: int, idx: int, dur: float) -> None:
        out = self.frame_path(e.key, idx)
        if out.exists():
            self.stats["frames_cached"] += 1
        else:
            with self._cv:
                if tok != self._pv_tok:
                    return
            t = strip_times(dur)[idx]
            ok = self._grab(e.path, t, out, tok=tok, timeout=15)
            if ok and self._same_as_other(e.key, idx, out):
                # 키프레임 간격이 긴 영상: 앞 장면과 같은 키프레임이 나옴 → 이 장면만 정확한 위치로 다시
                ok = self._grab(e.path, t, out, fast=False, tok=tok, timeout=15) or out.exists()
                self.stats["frames_exact"] += 1
            elif not ok:
                ok = self._grab(e.path, t, out, fast=False, tok=tok, timeout=15)
            if not ok:
                if tok == self._pv_tok:
                    self.frame_ready.emit(e.key, idx, QImage())
                return
            self.stats["frames"] += 1
        img = QImage(str(out))
        self.frame_ready.emit(e.key, idx, img)

    def _same_as_other(self, key: str, idx: int, out: Path) -> bool:
        """방금 만든 장면이 같은 영상의 다른 장면과 바이트까지 같은지 (같은 키프레임 → 같은 JPG)."""
        try:
            data = out.read_bytes()
        except OSError:
            return False
        for j in range(STRIP_FRAMES):
            if j == idx:
                continue
            other = self.frame_path(key, j)
            try:
                if other.stat().st_size == len(data) and other.read_bytes() == data:
                    return True
            except OSError:
                continue
        return False

    # ------------------------------------------------------------------ 캐시 정리
    def cleanup(self, max_bytes: int = CACHE_MAX) -> None:
        """디스크 캐시가 너무 크면 오래된 것부터 지운다 (하루 한 번, 작업 스레드)."""
        stamp = self.root / "last_clean"
        try:
            if stamp.exists() and time.time() - stamp.stat().st_mtime < 86400:
                return
            stamp.touch()
        except OSError:
            return
        files: list[tuple[float, int, Path]] = []
        total = 0
        for dirpath, _dirs, names in os.walk(self.root):
            for n in names:
                p = Path(dirpath) / n
                try:
                    st = p.stat()
                except OSError:
                    continue
                files.append((st.st_mtime, st.st_size, p))
                total += st.st_size
        if total <= max_bytes:
            return
        files.sort()
        target = int(max_bytes * 0.7)
        for _mt, size, p in files:
            if total <= target:
                break
            if p.name in ("last_clean", "shell_guard"):
                continue
            try:
                p.unlink()
                total -= size
            except OSError:
                pass
        for d in (self.root / "p").glob("*/*"):
            try:
                if d.is_dir() and not any(d.iterdir()):
                    shutil.rmtree(d, ignore_errors=True)
            except OSError:
                pass
