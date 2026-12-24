"""libmpv를 OpenGL로 그리는 Qt 위젯. 일반 재생과 360도 모드를 모두 담당한다.

일반 모드: mpv가 위젯의 기본 프레임버퍼에 직접 그린다 (하드웨어 디코딩 프레임이 GPU 안에 머문다).
360도 모드: mpv가 원본 해상도 크기의 오프스크린 텍스처에 그리고, 우리 셰이더가 그 텍스처를
시선 방향에 따라 투영해 화면에 그린다. CPU로 프레임을 복사하지 않으므로 8K에서도 부담이 없다.
"""
from __future__ import annotations

import ctypes
import math
from pathlib import Path
import os
import sys
import threading
import time
from typing import Any

from PySide6.QtCore import QByteArray, QEvent, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QMouseEvent, QNativeGestureEvent, QOpenGLContext, QSurfaceFormat, QWheelEvent
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from OpenGL import GL

from classplayer import bootstrap

bootstrap.setup_library_paths()
import mpv  # noqa: E402  (경로 설정 후에 import 해야 libmpv를 찾는다)

from classplayer.player.cloud_stream import CloudStreams  # noqa: E402
from classplayer.player.commands import CommandThread  # noqa: E402
from classplayer.player.quality import (  # noqa: E402
    DEBAND, QUALITY_MODES, TIER_OPTIONS, TIERS, judge_tier, load_class, remember_tier, starting_tier)
from classplayer.player.vsync import DisplayClock, create_clock, swap_interval  # noqa: E402
from classplayer.vr.shaders import FRAG_SRC, VERT_SRC  # noqa: E402
from classplayer.vr.stitch import flat, rot_matrix
from classplayer.vr.view import VrView  # noqa: E402

DRAG_THRESHOLD_PX = 4
SUB_EXTS = (".srt", ".smi", ".ass", ".ssa", ".vtt", ".sub")


def sibling_subtitles(path: str) -> list[tuple[str, str, str]]:
    """영상 옆의 같은 이름 자막 파일들 → (언어, 이름, 경로). '영상.ko.srt' 처럼 언어가 붙은 것도."""
    p = Path(path)
    out: list[tuple[str, str, str]] = []
    try:
        names = os.listdir(p.parent)
    except OSError:
        return out
    stem = p.stem.lower()
    for n in sorted(names):
        q = Path(n)
        if q.suffix.lower() not in SUB_EXTS:
            continue
        base = q.stem.lower()
        if base == stem:
            out.append(("", n, str(p.parent / n)))
        elif base.startswith(stem + "."):
            lang = base[len(stem) + 1:]
            out.append((lang, n, str(p.parent / n)))
    return out

# 영상 풀기(디코딩) 방식 — 설정 play/hwdec. 설정 › 영상 풀기 방식 메뉴에서 고른다.
#   auto   : 권장 (윈도우 = D3D11 로 풀고 복사, 맥 = 그래픽 카드 직접)
#   direct : 그래픽 카드 결과를 OpenGL 로 바로 넘김 (v0.6.1 까지의 기본, 윈도우에선 nvdec CUDA 연동 등)
#   dxva2  : 윈도우 예전 방식 DXVA2 로 풀고 복사
#   no     : CPU 로만 풀기
HWDEC_MODES = ("auto", "direct", "dxva2", "no")


def hwdec_value(mode: str, platform: str = sys.platform) -> str:
    """설정값 → mpv hwdec 값 (우선순위 목록).

    윈도우 '자동'은 2026-11-19 사용자 신고(소니 4K 56Mbps XAVC S 영상에서 옷 색이 늦게 따라오고 소리가 끊김,
    같은 파일이 맥·다른 플레이어에선 정상) 뒤로 OpenGL 연동(nvdec CUDA–GL, dxva2 NV_DX_interop) 대신
    윈도우 표준인 D3D11 로 풀어 평범한 메모리 그림으로 넘긴다. 드라이버마다 다른 연동 기능을 쓰지 않는 길.
    """
    win = platform.startswith("win")
    if mode == "no":
        return "no"
    if mode == "direct" or not win:
        return "auto-safe"
    if mode == "dxva2":
        return "dxva2-copy,auto-copy-safe"
    return "d3d11va-copy,auto-copy-safe"


def display_sync_default(platform: str = sys.platform) -> bool:
    """화면 박자 맞춤(video-sync=display-resample) 기본값: 윈도우·맥 켬.

    영상 시계(audio)로만 내보내면 모니터 박자와 한 칸씩 어긋나 끊겨 보인다 (2026-11-20 윈도우, 2026-12-24 맥 사용자 신고).
    맥은 처음에 껐었다: Qt 의 화면 교체 신호가 모니터 박자에 안 묶여 추정 주사율이 103~114Hz(실제 120)로 흔들렸기 때문.
    2026-12-24 부터 운영체제의 주사 시각(player/vsync.py)을 직접 써서 추정 119.8Hz·흔들림 0.05~0.14 로 맞는다.
    """
    return platform.startswith("win") or platform == "darwin"


# mpv_render_frame_info 의 flags (render.h)
FRAME_REDRAW, FRAME_REPEAT = 2, 4


def next_frame_flags(ctx: Any) -> int:
    """다음에 그릴 프레임의 성격. (python-mpv 의 ctx.next_frame_info 는 TypeError 가 나서 직접 부른다)"""
    info = mpv.MpvRenderFrameInfo()
    q = mpv.MpvRenderParam.__new__(mpv.MpvRenderParam)
    q.type_id = 11                                   # MPV_RENDER_PARAM_NEXT_FRAME_INFO
    q.data = ctypes.cast(ctypes.pointer(info), ctypes.c_void_p)
    mpv._mpv_render_context_get_info(ctx.handle, q)
    return int(info.flags)


_SOFTWARE_GL = ("llvmpipe", "softpipe", "swiftshader", "gdi generic", "basic render", "swrast", "lavapipe", "software")


def is_software_gl(renderer: str) -> bool:
    """그래픽 카드 없이 CPU 로 화면을 그리는 환경인지 (드라이버 없는 PC, 원격 데스크톱, 가상 머신, CI)."""
    r = (renderer or "").lower()
    return any(k in r for k in _SOFTWARE_GL)


def playback_too_slow(media_secs: float, wall_secs: float) -> bool:
    """재생 시간이 실제 흐른 시간보다 눈에 띄게 늦게 가는지 (박자 맞춤이 그리기 속도에 끌려가는 경우).
    2026-11-20 윈도우 CI(소프트웨어 렌더러, 초당 약 12장 그림): 박자 맞춤을 켜니 6초 동안 1.1초만 재생됐다."""
    return wall_secs >= 1.5 and media_secs < 0.85 * wall_secs


def sync_trouble(display_fps: float | None, estimated_fps: float | None, jitter: float | None) -> str:
    """화면 박자 맞춤이 이 PC 에서 제대로 안 되는지 (되면 ""). 화면 교체가 모니터 박자에 묶여 있지 않으면
    mpv 의 추정 주사율이 실제와 다르거나 흔들림이 커서, 박자 맞춤이 오히려 끊김을 만든다."""
    if display_fps and estimated_fps and abs(estimated_fps - display_fps) / display_fps > 0.05:
        return f"모니터 {display_fps:.0f}Hz 인데 화면 교체가 {estimated_fps:.0f}Hz 로 잡힘"
    if jitter is not None and jitter > 0.25:      # 잘 되는 화면은 0.01~0.1
        return f"화면 교체 흔들림이 큼 ({jitter:.2f})"
    return ""


def platform_options(platform: str = sys.platform) -> dict[str, Any]:
    """운영체제별로 더하는 mpv 옵션."""
    if platform.startswith("win"):
        return {
            # 소리 버퍼 0.2초(기본) → 0.5초: 무거운 영상에서 잠깐 밀려도 소리가 끊기지 않게.
            # 음량은 mpv 가 내보낼 때 적용하므로 음량 반응은 느려지지 않는다.
            "audio_buffer": 0.5,
            # 소프트웨어 디코딩 때 GPU 에 매핑된 메모리로 바로 풀기(direct rendering)를 끈다.
            # 윈도우 OpenGL 드라이버마다 동작이 달라 화면 깨짐 원인이 될 수 있다. 성능 차이는 작다.
            "vd_lavc_dr": "no",
        }
    return {}


def _get_proc_address(_ctx: Any, name: bytes) -> int:
    glctx = QOpenGLContext.currentContext()
    if glctx is None:
        return 0
    addr = glctx.getProcAddress(QByteArray(name))
    try:
        return int(addr) if addr else 0
    except TypeError:
        return 0


NO_CLOCK = "모니터 주사 시각을 알 수 없음"      # 박자 맞춤을 못 쓰는 까닭 가운데 다음 영상에서 다시 해 볼 것


class MpvWidget(QOpenGLWidget):
    # 재생 상태 (mpv 스레드에서 발생 → Qt가 메인 스레드로 큐잉)
    position_changed = Signal(float)
    duration_changed = Signal(float)
    pause_changed = Signal(bool)
    video_size_changed = Signal(int, int)
    media_title_changed = Signal(str)
    file_loaded = Signal(str)
    load_failed = Signal(int)
    audio_failed = Signal()            # 따로 받는 소리 주소(유튜브)를 못 열었다 → 영상만 소리 없이 재생되는 중
    subs_changed = Signal(bool)        # 자막이 화면에 나오는지          # 열기 실패 (mpv 오류 번호)
    eof_reached = Signal()
    hwdec_changed = Signal(str)
    hwdec_error = Signal(int)         # 하드웨어 디코딩 오류 (이 파일에서 몇 번째)
    screenshot_done = Signal(str, bool)   # 캡처 저장 끝 (경로, 성공)
    volume_changed = Signal(float)
    mute_changed = Signal(bool)
    codec_changed = Signal(str)
    log_message = Signal(str, str, str)
    buffering_changed = Signal(bool)
    quality_judged = Signal(str, str, str, float)   # 자동 품질: 그래픽 카드, 영상 무게, 다음에 쓸 단계, 한 프레임 그리는 시간(ms)
    # 사용자 입력
    clicked = Signal()
    double_clicked = Signal()
    mouse_moved = Signal()
    wheel_scrolled = Signal(int)      # 360도 모드가 아닐 때의 휠 (볼륨 등)
    vr_changed = Signal(object)       # VrView 스냅샷
    _request_update = Signal()

    def __init__(self, parent=None, *, ytdl_path: str | None = None, js_runtime: str | None = None,
                 stream_max_height: int = 2160, vr_hq: bool = True, vr_max_magnification: float = 3.0,
                 hwdec_mode: str = "auto", display_sync: bool | None = None, sync_bad_renderer: str = "",
                 quality: str = "auto", quality_memory: dict[str, str] | None = None):
        super().__init__(parent)
        fmt = QSurfaceFormat()
        fmt.setVersion(3, 3)
        fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
        fmt.setSwapInterval(swap_interval())
        self.setFormat(fmt)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setMinimumSize(320, 180)

        if display_sync is None:
            display_sync = display_sync_default()
        self.display_sync = bool(display_sync)
        self.sync_fallback = ""            # 박자 맞춤을 저절로 끈 까닭 (환경 정보에 표시)
        self.sync_bad_renderer = sync_bad_renderer   # 전에 박자 맞춤이 안 맞았던 그래픽 카드 (설정에 기억)
        opts: dict[str, Any] = {
            "vo": "libmpv",
            "hwdec": hwdec_value(hwdec_mode),
            "keep_open": "yes",
            "idle": "yes",
            "osc": False,
            "input_default_bindings": False,
            "input_vo_keyboard": False,
            "ytdl": False,                   # 내장 유튜브 스크립트는 인터넷 주소를 직접 열 때만 켠다 (_set_ytdl_hook)
            "ytdl_format": (f"bestvideo[height<={stream_max_height}]+bestaudio/"
                            f"best[height<={stream_max_height}]/best"),
            "cache": "yes",
            "demuxer_max_bytes": "800MiB",
            "demuxer_max_back_bytes": "200MiB",
            "sub_auto": "fuzzy",
            # 화면 박자 맞춤 (2026-11-20 사용자 신고: 윈도우에서 미디어 플레이어보다 끊기는 느낌).
            # 'audio' 는 영상 시계로만 내보내 모니터 주사율(60Hz)과 한 박자씩 어긋났다(맥 120Hz 실측 26%).
            # display-resample: 모니터 박자에 맞춰 프레임을 내보내고 소리를 0.1% 안팎으로 맞춘다.
            # 화면 교체 시각은 frameSwapped → report_swap, 주사율은 display-fps-override 로 알려 준다.
            "video_sync": os.environ.get("CLASSPLAYER_VIDEO_SYNC",
                                         "display-resample" if display_sync else "audio"),
            "volume_max": 150,
            # 그리기는 표시 시각까지 기다리지 않는다(_render). 그래서 mpv 가 표시 시각에 맞춰 프레임을 내놓게 한다.
            "video_timing_offset": 0,
        }
        opts.update(platform_options())
        opts.update({k.replace("-", "_"): v for k, v in DEBAND.items()})
        self.quality = quality if quality in QUALITY_MODES else "auto"
        self.quality_memory = dict(quality_memory or {})   # "그래픽 카드|영상 무게" → 재 본 결과 알맞은 단계
        self._tier_now = ""                # 지금 영상에서만 낮춘 단계 (다음 영상은 기억한 단계로 다시)
        self.quality_tier = ""             # 지금 적용한 단계 (fast/balanced/high)
        self.quality_cost = 0.0            # 이 영상에서 잰 한 프레임 그리는 시간 (ms)
        self._cost_samples: list[float] = []
        self._cost_wait = -1               # 다음 표본까지 건너뛸 프레임 수 (-1 = 재지 않음)
        self._cost_from = 0.0
        self._cost_drops0 = -1
        self.hwdec_mode = hwdec_mode if hwdec_mode in HWDEC_MODES else "auto"
        self.hwdec_errors = 0         # 이 파일에서 하드웨어 디코딩 오류 수 (진단·안내용)
        self.cloud_target = ""        # 지금 드라이브 방식(cpcloud://)으로 연 파일 (실패하면 앱이 일반 방식으로 다시 연다)
        # 화면 준비(렌더 컨텍스트)가 생기기 전에 들어온 재생 요청. libmpv 는 그 전에 영상 출력을 시작하면
        # "No render context set" 으로 영상을 포기한다 (탐색기 '연결 프로그램'으로 열 때 창보다 파일이 먼저 옴)
        self._pending_play: tuple | None = None
        self.gl_renderer = ""         # 그래픽 카드 이름 (환경 정보)
        script_opts = []
        if ytdl_path:
            script_opts.append(f"ytdl_hook-ytdl_path={ytdl_path}")
        if script_opts:
            opts["script_opts"] = ",".join(script_opts)
        if js_runtime:
            opts["ytdl_raw_options"] = f"js-runtimes={js_runtime}"

        # mpv 가 알려 준 값 (화면 스레드는 mpv 에 묻지 않고 이것만 읽는다 — player/commands.py 참고)
        self._seen: dict[str, Any] = {}
        self._cmds = CommandThread(lambda e: self.log_message.emit("warn", "mpv", str(e)))
        self._seek_lock = threading.Lock()
        self._seek_next: tuple[float, str] | None = None    # 아직 못 보낸 이동 (연달아 누르면 하나로 합친다)
        self.mpv = mpv.MPV(log_handler=self._on_log, loglevel="info", **opts)
        # 드라이브 파일은 앱이 조각으로 받아 넘긴다 (cpcloud://, player/cloud_stream.py)
        try:
            self.cloud: CloudStreams | None = CloudStreams(self.mpv)
        except Exception as e:  # noqa: BLE001
            self.cloud = None
            print(f"[cloud] 드라이브 스트림 등록 실패: {e}")
        self.ctx: mpv.MpvRenderContext | None = None
        self._proc_addr = None

        self._video_w = 0
        self._video_h = 0
        self._dims_seen: tuple[Any, Any] = (None, None)    # 마지막으로 알린 (dw, dh)
        self.vr = VrView(hq=vr_hq, max_magnification=vr_max_magnification)
        self.vr_enabled = False
        self._vr_ok = False
        self._vr_tex = 0
        self._vr_fbo = 0
        self._vr_size = (0, 0)
        self._vr_drawn: tuple[int, int, int] = (0, 0, 0)     # 영상을 그려 둔 텍스처 (fbo, 폭, 높이)
        self._prog = 0
        self._vao = 0
        self._uniforms: dict[str, int] = {}
        self._max_tex = 4096
        self._flip_y = 0
        self._last_mag_key = None

        self.dual_lens_px = int(os.environ.get("CLASSPLAYER_DUAL_LENS_PX", "0") or 0)
        self._ytdl_hook = False
        self._lavfi = ""                 # 두 렌즈 합치기 필터 (지금 mpv 에 준 값)
        self._pending_subs: list[tuple[str, str, str]] = []
        self._stream_audio_url = ""      # play_stream 으로 따로 연 소리 주소 (못 열면 audio_failed)
        self._press_pos: QPointF | None = None
        self._drag_last: QPointF | None = None
        self._dragged = False

        self._clock: DisplayClock | None = None    # 모니터 주사 시각 (박자 맞춤의 기준). 없으면 frameSwapped 를 쓴다
        self._clock_hz = 0.0                       # mpv 에 알려 준 실제 주사율
        self._swap_reported = False                # 화면 교체를 한 번이라도 알렸는지 (그 뒤로는 계속 알려야 함)
        self._last_frame_at = 0.0                  # 마지막으로 그릴 것이 온 때
        self.last_seek_at = 0.0                    # 마지막으로 옮긴 때 (옮긴 직후의 멈춤은 느린 인터넷으로 치지 않음)
        self._clock_worked = False
        self._clock_idle = QTimer(self)            # 쉬고 있으면 시계를 끈다
        self._clock_idle.setInterval(1000)
        self._clock_idle.timeout.connect(self._rest_clock)
        self._frame_fresh = True                   # 아직 안 그린 새 영상 프레임이 있는지 (360도에서 시점만 돌릴 때 씀)
        self.repeat_skipped = 0                    # 다시 그리지 않고 넘긴 '같은 장면' 수 (진단용)

        self._request_update.connect(self._on_frame_ready, Qt.ConnectionType.QueuedConnection)
        self.video_size_changed.connect(self._set_video_size)
        # 앞 영상과 크기가 같으면 크기 신호가 다시 오지 않으므로, 파일이 바뀔 때도 품질 단계를 다시 고른다
        self.file_loaded.connect(self._quality_for_new_file)

        m = self.mpv
        # 재생 위치는 초당 약 8번만 알린다 (매 프레임 알리면 화면 그리기 쪽 메인 스레드가 바빠져 박자가 흔들림)
        self._pos_last = (-10.0, 0.0)          # (보낸 위치, 보낸 시각)
        def watch(name: str, handler=None) -> None:
            """값이 바뀔 때마다 기억해 두고, 필요하면 신호도 보낸다 (mpv 이벤트 스레드)."""
            self._seen[name] = None

            def on_change(_n, v) -> None:
                self._seen[name] = v
                if handler is not None:
                    handler(v)
            m.observe_property(name, on_change)
        watch("time-pos", self._on_time_pos)
        watch("duration", lambda v: self.duration_changed.emit(float(v or 0.0)))
        watch("pause", lambda v: self.pause_changed.emit(bool(v)))
        watch("video-out-params", self._on_dims)
        watch("media-title", lambda v: self.media_title_changed.emit(str(v or "")))
        # 하드웨어 디코딩이 실패해 CPU 로 넘어가면 "no" 가 온다 → 그것도 알린다
        watch("hwdec-current", lambda v: v is not None and self.hwdec_changed.emit(str(v)))
        watch("video-codec", lambda v: self.codec_changed.emit(str(v or "")))
        watch("volume", lambda v: self.volume_changed.emit(float(v or 0.0)))
        watch("mute", lambda v: self.mute_changed.emit(bool(v)))
        watch("eof-reached", lambda v: self.eof_reached.emit() if v else None)
        watch("sid", lambda v: self.subs_changed.emit(v not in (False, None, "no", 0)))
        watch("paused-for-cache", lambda v: self.buffering_changed.emit(bool(v)))
        for name in ("speed", "seeking", "track-list", "metadata", "container-fps", "cache-speed",
                     "frame-drop-count"):
            watch(name)

        @m.event_callback("end-file")
        def _ended(event):
            try:
                d = getattr(event, "data", None)
                if d is not None and int(getattr(d, "reason", -1)) == 4:   # MPV_END_FILE_REASON_ERROR
                    self.load_failed.emit(int(getattr(d, "error", 0)))
            except Exception:  # noqa: BLE001
                pass

        @m.event_callback("file-loaded")
        def _loaded(_event):
            self.hwdec_errors = 0
            self._cmds.do(self._announce_loaded)

    def _announce_loaded(self) -> None:
        """새 파일이 열렸다: 받는 쪽이 바로 쓰는 값을 새로 읽어 두고 알린다 (명령 스레드).
        값이 바뀌었다는 알림은 이 소식보다 늦게 와서, 그냥 알리면 앞 영상의 트랙 목록을 보게 된다."""
        for name in ("track-list", "metadata", "container-fps", "duration"):
            self._seen[name] = self._ask(name)
        self.file_loaded.emit(str(self._ask("path") or ""))

    # ------------------------------------------------------------------ mpv 콜백
    def _on_log(self, level: str, component: str, message: str) -> None:
        if component == "libmpv_render" and "Suspected software renderer" in message and self.display_sync \
                and not self.sync_fallback:
            # mpv 가 스스로 알아챈 '그래픽 카드 없이 그리는 화면' (렌더 컨텍스트를 만들 때, 파일을 열기 전)
            self.sync_fallback = "그래픽 카드 없이 그리는 화면"
            self.set_prop("video-sync", "audio")
        if component == "vd" and "Using hardware decoding (" in message:
            self.hwdec_changed.emit(message.split("(", 1)[1].split(")", 1)[0])
            return
        if component == "vd" and "(hardware decoding)" in message:
            # 그래픽 카드가 프레임을 못 풀었다: 그 자리 화면이 번지고, 3번이면 mpv 가 CPU 로 바꾼다
            self.hwdec_errors += 1
            self.hwdec_error.emit(self.hwdec_errors)
        audio_url = getattr(self, "_stream_audio_url", "")     # mpv 를 만드는 중에도 로그가 온다
        if component == "cplayer" and message.startswith("Can not open external file") and audio_url:
            # 2026-12-19 사용자 신고 '유튜브 영상 소리가 안 나옴': 영상은 열리고 소리 주소만 403 이면 mpv 는
            # 소리 없이 계속 재생한다(오류로 끝나지 않음) → 앱이 알아채고 주소를 새로 받게 알린다
            from urllib.parse import unquote
            if unquote(audio_url)[:160] in unquote(message):
                self.audio_failed.emit()
        if level in ("info", "v", "debug", "trace"):
            return
        self.log_message.emit(level, component, message.rstrip())

    def _on_dims(self, value: Any) -> None:
        """영상 표시 크기 (video-out-params 의 dw·dh 를 한 번에 받는다).

        mpv 가 알려 준 값만 쓴다. 이 함수는 mpv 이벤트 스레드에서 도는데, 여기서 mpv 에 다시 물으면(dwidth 읽기)
        끄는 중(terminate)과 겹칠 때 이미 닫힌 핸들을 써서 죽는다 (2026-11-30 탐색기 종료 때 Segmentation fault 실측).
        dwidth·dheight 를 따로 관찰하면 파일이 바뀔 때 '새 폭 + 옛 높이' 가 잠깐 나와서 한 묶음 값을 쓴다.
        """
        if not isinstance(value, dict):
            self._dims_seen = (None, None)          # 파일이 바뀌는 중 → 다음 크기는 꼭 알린다
            return
        w, h = value.get("dw"), value.get("dh")
        if w and h and (w, h) != self._dims_seen:
            self._dims_seen = (w, h)
            self.video_size_changed.emit(int(w), int(h))

    def _set_video_size(self, w: int, h: int) -> None:
        self._video_w, self._video_h = w, h
        self.apply_quality(self._video_load()[0])      # 영상 무게(4K 60fps 등)에 맞는 단계로, 그리는 시간도 다시 잰다
        self.update()

    def _on_mpv_update(self) -> None:
        self._request_update.emit()

    def _on_frame_ready(self) -> None:
        """mpv 가 그릴 것이 생겼다고 알림 (메인 스레드).

        박자 맞춤에서는 모니터 주사마다(초당 60~120번) 오는데 대부분은 '방금 그린 장면 그대로'다. 그건 그린 것으로만
        치고 창을 다시 그리지 않는다. 박자는 주사 시계가 잡으므로 창을 다시 그려야 할 이유가 없다.
        창이 안 보일 때(최소화, 음악 화면)도 그린 것으로만 친다: Qt 가 그리기를 건너뛰면 mpv 가 프레임마다 0.2초씩 기다린다.
        """
        ctx = self.ctx
        if ctx is None:
            return
        self._last_frame_at = time.monotonic()
        try:
            if self._clock is not None and not self._clock.running:
                self._start_clock()
            if ctx.update():
                same = False
                if self._clock is not None and self._clock.running:
                    flags = next_frame_flags(ctx)
                    same = bool(flags & FRAME_REPEAT and not flags & FRAME_REDRAW)
                hidden = not self._on_screen()
                if same or hidden:
                    self._skip_frame()
                    self.repeat_skipped += 1
                    self._frame_fresh = self._frame_fresh or hidden
                    return
        except Exception as e:  # noqa: BLE001
            self.log_message.emit("warn", "render", str(e))
        self._frame_fresh = True
        self.update()

    def _on_screen(self) -> bool:
        if not self.isVisible():
            return False
        win = self.window().windowHandle()
        return win is None or win.isExposed()

    def _skip_frame(self) -> None:
        self.makeCurrent()
        try:
            self.ctx.render(skip_rendering=True, block_for_target_time=False)
        finally:
            self.doneCurrent()

    def _render(self, **kw) -> None:
        """mpv 그리기. 표시 시각까지 기다리지 않는다.

        2026-12-24 실측: 기본값(기다림)은 메인 스레드를 81~89% 붙잡아 버튼 반응이 52~73ms 늦고(최대 130ms),
        그 사이 다른 일이 끼면 프레임이 밀려 끊겨 보였다. 기다리지 않으면 2~8%, 반응 5ms.
        (주의: ctx.block_for_target_time = False 로 미리 정해 두는 건 mpv 0.42 에서 죽는다 → 그릴 때마다 넘긴다)
        """
        self.ctx.render(block_for_target_time=False, **kw)

    def _on_time_pos(self, v: Any) -> None:
        pos = float(v or 0.0)
        last_pos, last_t = self._pos_last
        now = time.monotonic()
        if now - last_t >= 0.12 or abs(pos - last_pos) > 0.5 or pos == 0.0:
            self._pos_last = (pos, now)
            self.position_changed.emit(pos)

    def _on_frame_swapped(self) -> None:
        """주사 시계를 못 쓰는 환경에서만: 화면이 바뀐 순간을 박자로 알린다.

        한 번이라도 알렸으면 박자 맞춤을 끈 뒤에도 계속 알려야 한다. mpv 는 첫 알림 뒤로 프레임마다 다음 알림을
        0.2초까지 기다린다 → v0.7.2 까지는 재생 중에 박자 맞춤이 꺼지면(저절로든 메뉴로든) 초당 4장으로 떨어졌다
        (2026-12-24 재현: 4초에 130장 누락). 주사 시계도 같은 까닭으로 끄지 않는다.
        """
        if self.ctx is None or (self._clock is not None and self._clock.running):
            return
        if self._swap_reported or (self.display_sync and not self.sync_fallback):
            try:
                self._swap_reported = True
                self.ctx.report_swap()
            except Exception:  # noqa: BLE001
                pass

    def _on_vsync(self) -> None:
        """모니터 주사 (시계 스레드에서). 렌더 컨텍스트는 시계를 멈춘 뒤에만 지운다."""
        ctx = self.ctx
        if ctx is not None:
            self._swap_reported = True
            ctx.report_swap()

    def _start_clock(self) -> None:
        """주사 시계를 켠다 (박자 맞춤을 쓸 때만. 한 번 켠 시계는 박자 맞춤을 꺼도 계속 쓴다 — _on_frame_swapped 참고)."""
        if self.sync_fallback == NO_CLOCK and self.display_sync:
            self.sync_fallback = ""        # 모니터가 꺼진 채 시작했던 경우 등: 다음 영상을 열 때 다시 해 본다
            self.set_prop("video-sync", "display-resample")
        if self.ctx is None or (self._clock is None and (not self.display_sync or self.sync_fallback)):
            return
        self._last_frame_at = time.monotonic()
        if self._clock is None:
            self._clock = create_clock(self._on_vsync)
        if self._clock is None:
            self._no_clock()
            return
        self._place_clock()
        if self._clock.start():
            self._clock_worked = True
            self._clock_idle.start()
        elif not self._clock_worked:       # (되던 시계가 잠깐 안 켜지는 것은 모니터가 꺼진 때 → 다음 프레임에 다시)
            self._clock.close()
            self._clock = None
            self._no_clock()

    def _no_clock(self) -> None:
        if sys.platform == "darwin":          # 맥의 frameSwapped 는 박자로 쓸 수 없다
            self.fall_back_sync(NO_CLOCK)

    def _rest_clock(self) -> None:
        """멈춰 두었거나 재생할 것이 없으면 시계를 쉬게 한다 (노트북 배터리). 다음 프레임이 오면 다시 켜진다."""
        if self._clock is None or not self._clock.running:
            self._clock_idle.stop()
        elif time.monotonic() - self._last_frame_at > 3.0:
            self._clock.stop()
            self._clock_idle.stop()
        elif self._clock.stalled():        # 재생 중인데 신호가 끊김 (모니터가 꺼졌다 켜짐 등) → 다시 켠다
            self._clock.stop()
            self._place_clock()
            self._clock.start()

    @property
    def clock_name(self) -> str:
        return self._clock.name if self._clock is not None else "화면 교체 신호"

    def _place_clock(self) -> None:
        if self._clock is not None:
            try:
                c = self.mapToGlobal(self.rect().center())
                self._clock.set_position(c.x(), c.y())
            except Exception:  # noqa: BLE001
                pass

    def update_display_fps(self, *_a) -> None:
        """지금 창이 있는 모니터의 주사율을 mpv 에 알린다 (모니터를 옮기거나 주사율이 바뀌면 다시)."""
        try:
            self._place_clock()
            self._clock_hz = 0.0
            scr = self.screen()
            hz = float(scr.refreshRate()) if scr is not None else 0.0
            if 20.0 <= hz <= 500.0:
                self.set_prop("display-fps-override", hz)
                self.display_hz = hz
        except Exception:  # noqa: BLE001
            pass

    def _match_clock_rate(self) -> None:
        """주사 시계로 잰 실제 주사율이 운영체제가 알려 준 값과 2% 넘게 다르면 잰 값을 쓴다
        (모니터 두 대의 주사율이 다르거나, 절전으로 주사율을 낮춘 노트북)."""
        hz = self._clock.rate() if self._clock is not None and self._clock.running else 0.0
        if not 20.0 <= hz <= 500.0:
            return
        now = self._clock_hz or getattr(self, "display_hz", 0.0)
        if not now or abs(hz - now) / now > 0.02:
            self.set_prop("display-fps-override", hz)
            self._clock_hz = hz

    def set_display_sync(self, on: bool) -> None:
        """화면 박자 맞춤 켜기/끄기 (재생 중에도 바로)."""
        self.display_sync = bool(on)
        self.sync_fallback = ""
        self.set_prop("video-sync", "display-resample" if on else "audio")
        if on:
            self.update_display_fps()
            self._start_clock()

    def check_display_sync(self, media_secs: float = 0.0, wall_secs: float = 0.0) -> str:
        """재생 중 1초마다 부른다: 이 PC 에서 박자 맞춤이 제대로 안 되면 영상 시계 방식으로 돌아가고 까닭을 돌려준다.

        media_secs/wall_secs: 감시를 시작한 뒤 재생된 시간 / 실제로 흐른 시간 (재생이 끌려가는지 보기).
        """
        if not self.display_sync or self.sync_fallback:
            return ""
        self._match_clock_rate()
        why = "재생이 화면 그리기 속도에 끌려 느려짐" if playback_too_slow(media_secs, wall_secs) else ""
        if not why and wall_secs >= 2.0 and (self._clock is None or not self._clock.running):
            # (주사 시계를 쓰면 박자는 운영체제가 준 것이라 볼 필요가 없다)
            why = sync_trouble(self.property("display-fps"), self.property("estimated-display-fps"),
                               self.property("vsync-jitter"))
        if why:
            self.fall_back_sync(why)
        return why

    def fall_back_sync(self, why: str) -> None:
        """이번 실행 동안 영상 시계(audio) 방식으로."""
        self.sync_fallback = why
        self.set_prop("video-sync", "audio")
        self.log_message.emit("warn", "sync", f"화면 박자 맞춤을 끔: {why}")

    def _watch_screen(self) -> None:
        win = self.window().windowHandle() if self.window() else None
        if win is None or getattr(self, "_screen_watched", None) is win:
            return
        self._screen_watched = win
        win.screenChanged.connect(self._on_screen_changed)
        self._on_screen_changed(win.screen())

    def _on_screen_changed(self, scr) -> None:
        if scr is not None:
            try:
                scr.refreshRateChanged.connect(self.update_display_fps)
            except Exception:  # noqa: BLE001
                pass
        self.update_display_fps()

    # ------------------------------------------------------------------ 재생 품질
    def _video_load(self) -> tuple[str, float]:
        fps = float(self.property("container-fps", 0.0) or 0.0)
        return load_class(self._video_w, self._video_h, fps), fps

    def wanted_tier(self, load: str = "normal") -> str:
        """지금 설정에서 쓸 화질 처리 단계."""
        if self.quality != "auto":
            return self.quality
        known = self.quality_memory.get(f"{self.gl_renderer}|{load}")
        return known or starting_tier(self.gl_renderer, is_software_gl(self.gl_renderer))

    def _quality_for_new_file(self, _path: str = "") -> None:
        self._tier_now = ""
        if self._video_w:
            self.apply_quality(self._video_load()[0])

    def set_quality(self, mode: str) -> None:
        """재생 품질 바꾸기 (재생 중에도 바로 적용)."""
        self._tier_now = ""
        self.quality = mode if mode in QUALITY_MODES else "auto"
        self.apply_quality(self._video_load()[0])

    def apply_quality(self, load: str = "normal") -> None:
        tier = self._tier_now or self.wanted_tier(load)
        if tier != self.quality_tier:
            opts = list(TIER_OPTIONS[tier].items())
            for k, v in reversed(opts) if tier == "fast" else opts:     # 단순한 확대로 바꾸기 전에 거기 딸린 처리부터 끈다
                self.set_prop(k, v)
            self.quality_tier = tier
        self._restart_cost()

    def _restart_cost(self) -> None:
        """이 영상에서 그리는 시간을 다시 잰다 ('자동'일 때만, 1.5초 뒤부터 8번)."""
        self._cost_samples = []
        self._cost_wait = 0 if self.quality == "auto" and not is_software_gl(self.gl_renderer) else -1
        self._cost_from = time.monotonic() + 1.5       # 여는 순간은 셰이더 준비·소리 장치 깨우기로 느려서 뺀다
        self._cost_drops0 = -1

    def _sample_cost(self, started: float) -> None:
        """그래픽 카드가 이 프레임을 다 그릴 때까지 기다려 걸린 시간을 잰다. 10프레임에 한 번, 모두 8번뿐."""
        if self._cost_wait < 0 or time.monotonic() < self._cost_from:
            return
        if self._cost_drops0 < 0:
            self._cost_drops0 = int(self.property("frame-drop-count", 0) or 0)
        if self._cost_wait > 0:
            self._cost_wait -= 1
            return
        GL.glFinish()
        self._cost_samples.append((time.perf_counter() - started) * 1000)
        self._cost_wait = 10
        if len(self._cost_samples) < 8:
            return
        self._cost_wait = -1
        cost = sorted(self._cost_samples)[len(self._cost_samples) // 2]
        QTimer.singleShot(0, lambda: self._judge_quality(cost))      # 그리는 중에 옵션을 바꾸지 않는다

    def _judge_quality(self, cost: float) -> None:
        load, fps = self._video_load()
        self.quality_cost = cost
        if self.quality != "auto" or not self._video_w:
            return
        drops = int(self.property("frame-drop-count", 0) or 0) - self._cost_drops0
        tier = judge_tier(self.quality_tier, cost, 1000.0 / (fps if fps > 1 else 30.0), drops)
        lower = TIERS.index(tier) < TIERS.index(self.quality_tier)
        if not self._tier_now:                 # (이 영상에서 이미 낮춘 뒤에 잰 것은 기억하지 않는다)
            nxt = remember_tier(self.quality_memory, f"{self.gl_renderer}|{load}", self.quality_tier, tier,
                                int(time.time() // 86400))
            self.quality_judged.emit(self.gl_renderer, load, nxt, cost)
        if lower:
            self._tier_now = tier
            self.apply_quality(load)           # 버거우면 바로 낮춘다. 올리는 것은 다음 영상부터 (보는 중에 바뀌지 않게)

    # ------------------------------------------------------------------ 재생 제어
    @property
    def video_size(self) -> tuple[int, int]:
        return self._video_w, self._video_h

    @staticmethod
    def has_telemetry_srt(target: str) -> bool:
        """DJI 등 카메라가 영상 옆에 남기는 .SRT 는 자막이 아니라 촬영 기록(위치·ISO 등)이다."""
        p = Path(target)
        for ext in (".SRT", ".srt"):
            q = p.with_suffix(ext)
            try:
                if q.exists():
                    head = q.read_bytes()[:600].decode("utf-8", errors="ignore")
                    if "FrameCnt" in head or "[iso" in head or "[latitude" in head or "GPS(" in head:
                        return True
            except OSError:
                pass
        return False

    def play(self, target: str, cloud: bool = False, start: float = 0.0) -> None:
        if self.ctx is None:
            self._pending_play = ("play", (target, cloud, start), {})
            return
        self._play(target, cloud, start)

    def _play(self, target: str, cloud: bool = False, start: float = 0.0) -> None:
        """로컬 파일이나 일반 URL 재생 (mpv 내장 ytdl 훅 사용).

        cloud=True: 아직 이 컴퓨터에 다 받지 않은 드라이브 파일 → 앱의 조각 받기(cpcloud://)로 바로 재생.
        start: 이 위치(초)부터 (드라이브에서 다 받은 뒤 같은 자리에서 다시 열 때)
        """
        self._start_clock()
        self.set_dual_stream(False)
        local = not target.startswith(("http://", "https://"))
        cloud = cloud and local and self.cloud is not None
        self.cloud_target = target if cloud else ""

        def work(m) -> None:
            self._reset_stream_options(m)
            if not local:
                self._set_ytdl_hook(m, True)
            if start > 0:
                m["start"] = f"{start:.2f}"
            # 로컬 파일은 디스크에서 바로 읽으므로 큰 버퍼가 필요 없다 (11GB 360 영상에서 메모리 2.3GB → 줄임)
            # 드라이브 파일은 앱이 따로 64MB 를 앞서 받아 두므로 mpv 버퍼는 조금만 더
            m["demuxer-max-bytes"] = ("200MiB" if cloud else "150MiB") if local else "800MiB"
            m["demuxer-max-back-bytes"] = "50MiB" if local else "200MiB"
            telemetry = local and self.has_telemetry_srt(target)
            if cloud:
                m["sub-auto"] = "no"
                m["force-media-title"] = Path(target).name
                if not telemetry:
                    self._pending_subs = sibling_subtitles(target)     # 옆 자막은 mpv 가 못 찾으니 직접 붙인다
                m.play(self.cloud.url_for(target))
            else:
                # 촬영 기록 SRT 를 자막으로 불러와 화면을 덮지 않게
                m["sub-auto"] = "no" if telemetry else "fuzzy"
                m.play(target)
            m["pause"] = False
        self._seen["pause"] = False
        self.run(work)
        self.pause_changed.emit(False)

    def play_stream(self, video_url: str, audio_url: str = "", **kw) -> None:
        """앱에서 직접 푼 스트림 주소 재생. 영상/소리가 따로 오면 audio-files 로 합친다."""
        if self.ctx is None:
            self._pending_play = ("stream", (video_url, audio_url), kw)
            return
        self._play_stream(video_url, audio_url, **kw)

    def _play_stream(self, video_url: str, audio_url: str = "", *, title: str = "", user_agent: str = "",
                     subtitles: list[tuple[str, str, str]] | None = None, start: float = 0.0) -> None:
        self.cloud_target = ""
        self._start_clock()

        def work(m) -> None:
            self._reset_stream_options(m)
            m["demuxer-max-bytes"] = "800MiB"
            m["demuxer-max-back-bytes"] = "200MiB"
            if start > 0:
                m["start"] = f"{start:.1f}"     # 링크의 &t=23s 같은 시작 위치
            self._set_ytdl_hook(m, False)
            if audio_url:
                m["audio-files"] = [audio_url]
            self._stream_audio_url = audio_url
            if user_agent:
                m["user-agent"] = user_agent
            if title:
                m["force-media-title"] = title
            self._pending_subs = list(subtitles or [])
            m.play(video_url)
            m["pause"] = False
        self._seen["pause"] = False
        self.run(work)
        self.pause_changed.emit(False)

    DUAL_STREAM_FILTER = "[vid2][vid1]hstack[vo]"

    @staticmethod
    def dual_filter(swap: bool, lens_px: int = 0) -> str:
        """두 렌즈 합치기 lavfi-complex. lens_px 가 있으면 렌즈마다 그 크기(정사각형)로 줄인 뒤 붙인다.

        렌즈 좌표는 화면 비율(0~1)이라 줄여도 이음새 맞춤값은 그대로 맞는다.
        """
        a, b = ("vid1", "vid2") if swap else ("vid2", "vid1")
        if not lens_px:
            return f"[{a}][{b}]hstack[vo]"
        s = f"scale={lens_px}:{lens_px}:flags=fast_bilinear"
        return f"[{a}]{s}[l];[{b}]{s}[r];[l][r]hstack[vo]"

    def set_dual_lens_px(self, px: int) -> None:
        """두 렌즈 합칠 때 렌즈 한쪽의 해상도 (0 = 원본). 재생 중이면 바로 다시 적용."""
        self.dual_lens_px = max(0, int(px))
        on, swap = getattr(self, "_dual_args", (False, False))
        if on and self.dual_stream:
            self._lavfi = self.dual_filter(swap, self.dual_lens_px)
            self.set_prop("lavfi-complex", self._lavfi)

    def set_dual_stream(self, on: bool, swap: bool = False, order: str | None = None) -> None:
        """렌즈별 영상 스트림이 2개인 파일(Insta360 X4 insv 등)을 가로로 붙여 듀얼 피쉬아이 한 장으로 만든다.

        Insta360 X4 실측: 1번 스트림이 화면 반대쪽(바깥 풍경) 렌즈라 오른쪽(앞)에, 2번(화면 쪽) 렌즈를 왼쪽(뒤)에 둔다. 필터를 거치려면 복사형 하드웨어 디코딩이 필요하다.
        """
        if order:
            swap = order == "12"
        self._dual_args = (on, swap)
        want = self.dual_filter(swap, self.dual_lens_px) if on else ""
        if self._lavfi == want:
            return
        self._lavfi = want
        self.set_prop("hwdec", self._hwdec_for(on))
        self.set_prop("lavfi-complex", want)

    def _hwdec_for(self, dual: bool) -> str:
        if self.hwdec_mode == "no":
            return "no"
        # 두 렌즈 합치기(lavfi-complex)는 필터를 거치므로 복사형이어야 한다
        return "auto-copy-safe" if dual else hwdec_value(self.hwdec_mode)

    def set_hwdec_mode(self, mode: str) -> None:
        """영상 풀기 방식을 바꾼다. 재생 중이면 mpv 가 디코더를 다시 만들어 바로 적용된다."""
        self.hwdec_mode = mode if mode in HWDEC_MODES else "auto"
        self.hwdec_errors = 0
        self.set_prop("hwdec", self._hwdec_for(self.dual_stream))

    @property
    def dual_stream(self) -> bool:
        return bool(self._lavfi)

    def upgrade_audio(self, current_url: str, better_url: str) -> None:
        """지금 틀고 있는 (낮은 음질) 소리 대신 더 좋은 소리 주소를 붙여 고른다. 그새 다른 영상으로 바뀌었으면 안 함.

        유튜브가 좋은 소리 주소를 광고 시간만큼 막아 두었다가 풀어 줄 때 쓴다 (youtube.stream.ready_formats).
        실패하면(403 등) mpv 가 지금 소리를 그대로 둔다 — audio_failed 는 처음 연 소리 주소에만 반응한다.
        """
        def work(m) -> None:
            if better_url and self._stream_audio_url == current_url:
                m.command_async("audio-add", better_url, "select", "원래 음질")
        self.run(work, quiet=True)

    def _set_ytdl_hook(self, m, on: bool) -> None:
        """mpv 에 딸린 유튜브 스크립트 켜고 끄기. 바꿀 때마다 스크립트가 새로 뜨므로 달라질 때만."""
        if self._ytdl_hook != on:
            m["ytdl"] = on
            self._ytdl_hook = on
            if on:
                # 스크립트가 준비되기 전에 열면 유튜브 주소를 영상 파일로 알고 실패한다 (2026-12-24 실측).
                # 준비됐다는 알림이 따로 없어 잠깐 기다린다 (명령 스레드라 화면은 멈추지 않는다)
                time.sleep(0.4)

    def _reset_stream_options(self, m) -> None:
        """앞 영상에만 쓰던 옵션 지우기 (명령 스레드에서)."""
        self._pending_subs = []
        self._stream_audio_url = ""
        m["audio-files"] = []
        m["force-media-title"] = ""
        m["start"] = "none"

    def add_pending_subtitles(self) -> None:
        def work(m) -> None:
            subs, self._pending_subs = self._pending_subs, []
            for i, (lang, name, url) in enumerate(subs):
                # 인터넷 자막은 받는 데 시간이 걸리므로 기다리지 않는다 (다음 조작이 밀리지 않게)
                m.command_async("sub-add", url, "select" if i == 0 else "auto", name, lang)
        self.run(work)

    def stop(self) -> None:
        self.run(lambda m: m.command("stop"), quiet=True)

    def toggle_pause(self) -> None:
        self.set_pause(not self.property("pause", False))

    def set_pause(self, paused: bool) -> None:
        self.set_prop("pause", bool(paused))

    def seek_relative(self, seconds: float) -> None:
        self._seek(float(seconds), "relative")

    def seek_absolute(self, seconds: float, exact: bool = True) -> None:
        self._seek(float(seconds), "absolute+exact" if exact else "absolute+keyframes")

    def _seek(self, seconds: float, how: str) -> None:
        """옮기기. 앞의 이동을 아직 못 보냈으면 하나로 합쳐, 연달아 눌러도 밀리지 않고 마지막 자리로 바로 간다."""
        self.last_seek_at = time.monotonic()
        with self._seek_lock:
            waiting = self._seek_next
            if waiting is not None and how == "relative":
                seconds, how = waiting[0] + seconds, waiting[1]
            self._seek_next = (seconds, how)
            if waiting is not None:
                return

        def work(m) -> None:
            with self._seek_lock:
                nxt, self._seek_next = self._seek_next, None
            if nxt is not None:
                m.command("seek", nxt[0], nxt[1])
        self.run(work, quiet=True)            # 여는 중·열기 전에는 mpv 가 오류를 내므로 조용히 무시

    def frame_step(self, back: bool = False) -> None:
        self.run(lambda m: m.command("frame-back-step" if back else "frame-step"), quiet=True)

    def set_volume(self, volume: float) -> None:
        self.set_prop("volume", max(0.0, min(150.0, float(volume))))

    def toggle_mute(self) -> None:
        self.set_prop("mute", not self.property("mute", False))

    def set_speed(self, speed: float) -> None:
        self.set_prop("speed", float(speed))

    def cycle_subtitles(self) -> int:
        """다음 자막으로 (마지막 다음은 끔). 고른 자막 번호, 끔이면 0."""
        ids = [int(t.get("id") or 0) for t in (self.property("track-list", []) or []) if t.get("type") == "sub"]
        cur = self.property("sid", 0)
        i = ids.index(cur) + 1 if isinstance(cur, int) and cur in ids else 0
        nxt = ids[i] if i < len(ids) else 0
        self.set_prop("sid", nxt or "no")
        return nxt

    def cycle_audio(self) -> None:
        self.run(lambda m: m.command("cycle", "audio"), quiet=True)

    def screenshot(self, path: str) -> bool:
        """캡처를 시작한다. 끝나면 screenshot_done(경로, 성공) 신호.

        일반 화면: mpv 가 영상 원래 해상도(4K 면 3840×2160)로, 화면과 같은 색 처리를 거쳐 무손실 PNG 로 저장한다
            (보이는 자막 포함, 10비트 영상은 16비트 PNG). mpv 가 따로 스레드에서 저장하므로 재생이 멈추지 않는다.
            예전엔 창에 보이는 크기(grabFramebuffer)로 저장해 해상도가 낮았다 (2026-11-19 사용자 요청).
        360도: 지금 보는 시점을 원본 화소 밀도에 맞는 크기(최대 4096 폭)로 따로 그려 저장한다.
        """
        if self.vr_enabled and self._vr_ok and self._vr_tex:
            img = self._grab_vr_hq()
            if img is None or img.isNull():
                img = self.grabFramebuffer()

            def save() -> None:
                ok = (not img.isNull()) and img.save(path)
                self.screenshot_done.emit(path, bool(ok))
            threading.Thread(target=save, daemon=True).start()
            return True
        try:
            fut = self.mpv.command_async("screenshot-to-file", path, "subtitles")
        except Exception as e:  # noqa: BLE001
            self.log_message.emit("warn", "screenshot", str(e))
            return False

        def done(f) -> None:
            try:
                f.result()
                ok = os.path.exists(path)
            except Exception as e:  # noqa: BLE001
                self.log_message.emit("warn", "screenshot", str(e))
                ok = False
            self.screenshot_done.emit(path, ok)
        fut.add_done_callback(done)
        return True

    def screenshot_window(self, path: str) -> bool:
        """창에 보이는 크기 그대로 저장 (원본 해상도 캡처가 실패했을 때)."""
        img = self.grabFramebuffer()
        return (not img.isNull()) and img.save(path)

    def _grab_vr_hq(self) -> QImage | None:
        """360도 시점을 화면보다 크게(원본 1픽셀 ≈ 결과 1픽셀) 따로 그려 그림으로 돌려준다."""
        w, h = self._view_px()
        tw, th = self._vr_size
        v = self.vr
        if tw <= 0 or w <= 0:
            return None
        src_px = v.effective_full_width(tw) * v.fov / (2 * math.pi)      # 지금 시야에 들어온 원본 가로 픽셀 수
        limit = min(4096, self._max_tex)
        cw = int(max(w, min(src_px, limit)))
        ch = max(1, round(cw * h / w))
        if ch > limit:
            cw, ch = max(1, round(cw * limit / ch)), limit
        tex = fbo = 0
        self.makeCurrent()
        try:
            tex = int(GL.glGenTextures(1))
            GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
            GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, cw, ch, 0, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, None)
            GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
            fbo = int(GL.glGenFramebuffers(1))
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
            GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_COLOR_ATTACHMENT0, GL.GL_TEXTURE_2D, tex, 0)
            if GL.glCheckFramebufferStatus(GL.GL_FRAMEBUFFER) != GL.GL_FRAMEBUFFER_COMPLETE:
                return None
            self._draw_vr(fbo, cw, ch, tw, th, emit=False)
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
            GL.glPixelStorei(GL.GL_PACK_ALIGNMENT, 1)
            data = GL.glReadPixels(0, 0, cw, ch, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE)
            raw = bytes(data)
            img = QImage(raw, cw, ch, cw * 4, QImage.Format.Format_RGBA8888)
            # OpenGL 은 아래 줄부터 읽힌다 → 위아래 뒤집기 (grabFramebuffer 와 같은 방향)
            return img.mirrored(False, True).convertToFormat(QImage.Format.Format_RGB888)
        except Exception as e:  # noqa: BLE001
            self.log_message.emit("warn", "screenshot", f"360도 고해상도 캡처 실패: {e}")
            return None
        finally:
            try:
                if fbo:
                    GL.glDeleteFramebuffers(1, [fbo])
                if tex:
                    GL.glDeleteTextures(1, [tex])
                v.compute_magnification(w, tw)      # 화면 기준 확대 배율으로 되돌림
                self._restore_gl_state(int(self.defaultFramebufferObject()))
            finally:
                self.doneCurrent()

    def _ask(self, name: str) -> Any:
        """mpv 에 직접 물어본다 (대답을 기다림)."""
        try:
            return self.mpv._get_property(name)  # noqa: SLF001
        except Exception:  # noqa: BLE001
            return None

    def property(self, name: str, default: Any = None) -> Any:
        """mpv 값. 자주 쓰는 값은 mpv 가 알려 준 것을 기억해 두었다가 바로 돌려준다(watch). 나머지는 물어보고
        기다리므로 재생 중에 되풀이해서 부르지 말 것 (환경 정보처럼 가끔 쓰는 것만)."""
        v = self._seen[name] if name in self._seen else self._ask(name)
        return default if v is None else v

    def set_prop(self, name: str, value: Any) -> None:
        """mpv 값 바꾸기 (기다리지 않음, 시킨 차례대로)."""
        if name in self._seen:
            self._seen[name] = value
        self.run(lambda m: m.__setitem__(name, value))

    def run(self, fn, quiet: bool = False) -> None:
        """mpv 로 할 일을 명령 스레드에 맡긴다: fn(mpv)."""
        self._cmds.do(lambda: fn(self.mpv), quiet)

    # ------------------------------------------------------------------ 360도
    def set_vr_enabled(self, enabled: bool, projection: str | None = None, stereo: str | None = None) -> None:
        if projection:
            self.vr.projection = projection
        if stereo:
            self.vr.stereo = stereo
        self.vr_enabled = bool(enabled) and self._vr_ok
        if not self.vr_enabled and enabled and not self._vr_ok:
            self.log_message.emit("error", "vr", "360도 렌더러 초기화에 실패해 360도 모드를 켤 수 없습니다.")
        self.setCursor(Qt.CursorShape.OpenHandCursor if self.vr_enabled else Qt.CursorShape.ArrowCursor)
        self.update()
        self.vr_changed.emit(self.vr)

    def vr_reset(self) -> None:
        self.vr.reset()
        self.update()
        self.vr_changed.emit(self.vr)

    def vr_zoom(self, factor: float) -> None:
        self.vr.zoom(factor, self._view_px()[0], self._vr_size[0] or self._video_w)
        self.update()
        self.vr_changed.emit(self.vr)

    def vr_rotate_deg(self, dyaw: float, dpitch: float) -> None:
        self.vr.rotate(math.radians(dyaw), math.radians(dpitch))
        self.update()
        self.vr_changed.emit(self.vr)

    def set_vr_options(self, *, hq: bool | None = None, max_magnification: float | None = None) -> None:
        if hq is not None:
            self.vr.hq = hq
        if max_magnification is not None:
            self.vr.max_magnification = max_magnification
            self.vr.zoom(1.0, self._view_px()[0], self._vr_size[0] or self._video_w)
        self.update()
        self.vr_changed.emit(self.vr)

    def _view_px(self) -> tuple[int, int]:
        dpr = self.devicePixelRatioF()
        return max(1, int(self.width() * dpr)), max(1, int(self.height() * dpr))

    # ------------------------------------------------------------------ OpenGL
    def initializeGL(self) -> None:
        self._proc_addr = mpv.MpvGlGetProcAddressFn(_get_proc_address)
        self.ctx = mpv.MpvRenderContext(self.mpv, "opengl", opengl_init_params={"get_proc_address": self._proc_addr})
        self.ctx.update_cb = self._on_mpv_update
        self.display_hz = 0.0
        if os.environ.get("CLASSPLAYER_REPORT_SWAP", "1") != "0":
            self.frameSwapped.connect(self._on_frame_swapped)
            self._watch_screen()
        try:
            self._max_tex = int(GL.glGetIntegerv(GL.GL_MAX_TEXTURE_SIZE))
        except Exception:  # noqa: BLE001
            self._max_tex = 4096
        try:
            self.gl_renderer = self._read_gl_renderer()
            self.apply_quality()
            if self.display_sync and is_software_gl(self.gl_renderer):
                # 그래픽 카드 없이 그리면 화면 교체가 느려 박자 맞춤이 재생을 끌고 간다 → 처음부터 쓰지 않음
                self.fall_back_sync("그래픽 카드 없이 그리는 화면")
            elif self.display_sync and self.sync_bad_renderer and self.gl_renderer == self.sync_bad_renderer:
                # 재생 중에 바꾸면 시작이 늦거나 소리·영상이 잠깐 어긋나서, 파일을 열기 전(화면 준비 때) 미리 끈다
                self.fall_back_sync("이 컴퓨터에서 전에 맞지 않았음")
        except Exception:  # noqa: BLE001
            self.gl_renderer = ""
        try:
            self._init_vr_gl()
            self._vr_ok = True
        except Exception as e:  # noqa: BLE001
            self._vr_ok = False
            self.log_message.emit("error", "vr", f"셰이더 초기화 실패: {e}")
        if self._pending_play is not None:
            kind, args, kw = self._pending_play
            self._pending_play = None
            # 렌더 컨텍스트가 생긴 다음 이벤트에서 재생 (initializeGL 안에서 바로 열지 않는다)
            QTimer.singleShot(0, lambda: (self._play if kind == "play" else self._play_stream)(*args, **kw))

    def _read_gl_renderer(self) -> str:
        """그래픽 카드 이름 (OpenGL 판). 윈도우 CI 처럼 PyOpenGL 이 함수를 못 찾는 환경이 있어 Qt 로 먼저 읽는다."""
        def txt(v) -> str:
            if v is None:
                return ""
            return v.decode(errors="replace") if isinstance(v, (bytes, bytearray)) else str(v)
        rnd = ver = ""
        try:
            f = self.context().functions()
            rnd, ver = txt(f.glGetString(GL.GL_RENDERER)), txt(f.glGetString(GL.GL_VERSION))
        except Exception:  # noqa: BLE001
            pass
        if not rnd:
            try:
                rnd, ver = txt(GL.glGetString(GL.GL_RENDERER)), txt(GL.glGetString(GL.GL_VERSION))
            except Exception:  # noqa: BLE001
                pass
        return f"{rnd} (OpenGL {ver})" if rnd else ""

    def _compile(self, kind: int, src: str) -> int:
        sh = GL.glCreateShader(kind)
        GL.glShaderSource(sh, src)
        GL.glCompileShader(sh)
        if not GL.glGetShaderiv(sh, GL.GL_COMPILE_STATUS):
            raise RuntimeError(GL.glGetShaderInfoLog(sh).decode(errors="replace"))
        return sh

    def _init_vr_gl(self) -> None:
        vs = self._compile(GL.GL_VERTEX_SHADER, VERT_SRC)
        fs = self._compile(GL.GL_FRAGMENT_SHADER, FRAG_SRC)
        prog = GL.glCreateProgram()
        GL.glAttachShader(prog, vs)
        GL.glAttachShader(prog, fs)
        GL.glLinkProgram(prog)
        if not GL.glGetProgramiv(prog, GL.GL_LINK_STATUS):
            raise RuntimeError(GL.glGetProgramInfoLog(prog).decode(errors="replace"))
        GL.glDeleteShader(vs)
        GL.glDeleteShader(fs)
        self._prog = prog
        for name in ("u_tex", "u_texSize", "u_viewSize", "u_yaw", "u_pitch", "u_fov",
                     "u_projection", "u_stereo", "u_hq", "u_flipY", "u_fisheyeSwap",
                     "u_lensC0", "u_lensC1", "u_lensR0", "u_lensR1", "u_lensFov0", "u_lensFov1",
                     "u_globalRot", "u_backRot", "u_blend"):
            self._uniforms[name] = GL.glGetUniformLocation(prog, name)
        self._vao = GL.glGenVertexArrays(1)

    def _ensure_vr_target(self, vw: int, vh: int) -> tuple[int, int]:
        tw, th = min(vw, self._max_tex), min(vh, self._max_tex)
        if (tw, th) == self._vr_size and self._vr_tex:
            return self._vr_size
        self._release_vr_target()
        tex = GL.glGenTextures(1)
        GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
        GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, tw, th, 0, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, None)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S, GL.GL_CLAMP_TO_EDGE)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_T, GL.GL_CLAMP_TO_EDGE)
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        fbo = GL.glGenFramebuffers(1)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
        GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_COLOR_ATTACHMENT0, GL.GL_TEXTURE_2D, tex, 0)
        status = GL.glCheckFramebufferStatus(GL.GL_FRAMEBUFFER)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, self.defaultFramebufferObject())
        if status != GL.GL_FRAMEBUFFER_COMPLETE:
            GL.glDeleteFramebuffers(1, [fbo])
            GL.glDeleteTextures(1, [tex])
            raise RuntimeError(f"FBO 생성 실패 ({tw}x{th}, status={status})")
        self._vr_tex, self._vr_fbo, self._vr_size = int(tex), int(fbo), (tw, th)
        return self._vr_size

    def _release_vr_target(self) -> None:
        if self._vr_fbo:
            GL.glDeleteFramebuffers(1, [self._vr_fbo])
        if self._vr_tex:
            GL.glDeleteTextures(1, [self._vr_tex])
        self._vr_fbo = self._vr_tex = 0
        self._vr_size = (0, 0)
        self._vr_drawn = (0, 0, 0)

    def paintGL(self) -> None:
        if self.ctx is None:
            return
        started = time.perf_counter()
        w, h = self._view_px()
        target = int(self.defaultFramebufferObject())
        if self.vr_enabled and self._vr_ok and self._video_w > 0:
            try:
                tw, th = self._ensure_vr_target(self._video_w, self._video_h)
            except Exception as e:  # noqa: BLE001
                self._vr_ok = False
                self.vr_enabled = False
                self.log_message.emit("error", "vr", str(e))
                self._render(flip_y=True, opengl_fbo={"fbo": target, "w": w, "h": h})
                return
            # 시점만 돌릴 때는(새 영상 프레임 없음) 이미 그려 둔 원본 텍스처를 다시 쓴다 → 끌기 반응이 빨라짐
            fresh = self._frame_fresh or self._vr_drawn != (self._vr_fbo, tw, th)
            if fresh:
                self._frame_fresh = False
                self._render(flip_y=False, opengl_fbo={"fbo": self._vr_fbo, "w": tw, "h": th})
                self._vr_drawn = (self._vr_fbo, tw, th)
            self._draw_vr(target, w, h, tw, th)
        else:
            self._render(flip_y=True, opengl_fbo={"fbo": target, "w": w, "h": h})
            self._sample_cost(started)
        self._restore_gl_state(target)

    @staticmethod
    def _restore_gl_state(target: int) -> None:
        """mpv가 바꿔 둔 GL 상태를 되돌린다.

        그대로 두면 Qt가 이 위젯 위에 겹친 일반 위젯(전체화면 컨트롤바 등)을 합성할 때
        블렌딩·sRGB 설정이 꼬여 글자와 색이 흐릿하게 나온다.
        """
        try:
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, target)
            GL.glUseProgram(0)
            GL.glBindVertexArray(0)
            GL.glActiveTexture(GL.GL_TEXTURE0)
            GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
            GL.glDisable(GL.GL_DEPTH_TEST)
            GL.glDisable(GL.GL_SCISSOR_TEST)
            GL.glDisable(GL.GL_CULL_FACE)
            GL.glDisable(GL.GL_STENCIL_TEST)
            GL.glDisable(GL.GL_FRAMEBUFFER_SRGB)
            GL.glColorMask(GL.GL_TRUE, GL.GL_TRUE, GL.GL_TRUE, GL.GL_TRUE)
            GL.glDepthMask(GL.GL_TRUE)
            GL.glDisable(GL.GL_BLEND)
            GL.glBlendFuncSeparate(GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA, GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
            GL.glBlendEquation(GL.GL_FUNC_ADD)
            GL.glPixelStorei(GL.GL_UNPACK_ALIGNMENT, 4)
            GL.glPixelStorei(GL.GL_UNPACK_ROW_LENGTH, 0)
        except Exception:  # noqa: BLE001
            pass

    def _draw_vr(self, target: int, w: int, h: int, tw: int, th: int, emit: bool = True) -> None:
        v = self.vr
        mag = v.compute_magnification(w, tw)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, target)
        GL.glViewport(0, 0, w, h)
        GL.glDisable(GL.GL_DEPTH_TEST)
        GL.glDisable(GL.GL_BLEND)
        GL.glDisable(GL.GL_SCISSOR_TEST)
        GL.glDisable(GL.GL_CULL_FACE)
        GL.glUseProgram(self._prog)
        GL.glActiveTexture(GL.GL_TEXTURE0)
        GL.glBindTexture(GL.GL_TEXTURE_2D, self._vr_tex)
        wrap_s = GL.GL_REPEAT if (v.projection == "equirect" and v.stereo != "sbs") else GL.GL_CLAMP_TO_EDGE
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S, wrap_s)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_T, GL.GL_CLAMP_TO_EDGE)
        if mag < 1.0:
            # 축소 중에는 밉맵으로 앨리어싱을 막는다
            GL.glGenerateMipmap(GL.GL_TEXTURE_2D)
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR_MIPMAP_LINEAR)
        else:
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR)
        u = self._uniforms
        GL.glUniform1i(u["u_tex"], 0)
        GL.glUniform2f(u["u_texSize"], float(tw), float(th))
        GL.glUniform2f(u["u_viewSize"], float(w), float(h))
        GL.glUniform1f(u["u_yaw"], v.yaw)
        GL.glUniform1f(u["u_pitch"], v.pitch)
        GL.glUniform1f(u["u_fov"], v.fov)
        GL.glUniform1i(u["u_projection"], {"eac": 1, "dfisheye": 2}.get(v.projection, 0))
        st = v.stitch
        GL.glUniform1i(u["u_fisheyeSwap"], 1 if st.swap else 0)
        GL.glUniform2f(u["u_lensC0"], *st.c_front)
        GL.glUniform2f(u["u_lensC1"], *st.c_back)
        GL.glUniform1f(u["u_lensR0"], st.r_front)
        GL.glUniform1f(u["u_lensR1"], st.r_back)
        GL.glUniform1f(u["u_lensFov0"], math.radians(st.fov_front))
        GL.glUniform1f(u["u_lensFov1"], math.radians(st.fov_back))
        GL.glUniform1f(u["u_blend"], math.radians(st.blend))
        GL.glUniformMatrix3fv(u["u_globalRot"], 1, GL.GL_TRUE, flat(rot_matrix(st.g_yaw, st.g_pitch, st.g_roll)))
        GL.glUniformMatrix3fv(u["u_backRot"], 1, GL.GL_TRUE, flat(rot_matrix(st.back_yaw, st.back_pitch, st.back_roll)))
        GL.glUniform1i(u["u_stereo"], {"mono": 0, "tb": 1, "sbs": 2}.get(v.stereo, 0))
        GL.glUniform1i(u["u_hq"], 1 if v.hq else 0)
        GL.glUniform1i(u["u_flipY"], self._flip_y)
        GL.glBindVertexArray(self._vao)
        GL.glDrawArrays(GL.GL_TRIANGLES, 0, 3)
        GL.glBindVertexArray(0)
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        GL.glUseProgram(0)
        key = round(mag, 2)
        if emit and key != self._last_mag_key:
            self._last_mag_key = key
            self.vr_changed.emit(v)

    def shutdown(self) -> None:
        """종료 전에 반드시 호출: 렌더 컨텍스트를 GL 컨텍스트가 살아있는 동안 해제한다."""
        self._cmds.close()
        self._clock_idle.stop()
        if self._clock is not None:          # 렌더 컨텍스트보다 먼저: 시계 스레드가 지운 컨텍스트를 부르지 않게
            self._clock.close()
        if self.ctx is not None:
            try:
                self.makeCurrent()
                self.ctx.update_cb = None
                self.ctx.free()
                self._release_vr_target()
                if self._vao:
                    GL.glDeleteVertexArrays(1, [self._vao])
                if self._prog:
                    GL.glDeleteProgram(self._prog)
            except Exception:  # noqa: BLE001
                pass
            finally:
                self.ctx = None
                try:
                    self.doneCurrent()
                except Exception:  # noqa: BLE001
                    pass
        try:
            self.mpv.terminate()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 입력
    def mousePressEvent(self, e: QMouseEvent) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self._press_pos = e.position()
            self._drag_last = e.position()
            self._dragged = False
            if self.vr_enabled:
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        self.mouse_moved.emit()
        if self._press_pos is not None and (e.buttons() & Qt.MouseButton.LeftButton):
            p = e.position()
            if (p - self._press_pos).manhattanLength() > DRAG_THRESHOLD_PX:
                self._dragged = True
            if self.vr_enabled and self._drag_last is not None:
                dx = p.x() - self._drag_last.x()
                dy = p.y() - self._drag_last.y()
                k = self.vr.fov / max(1.0, float(self.width()))
                self.vr.rotate(-dx * k, dy * k)
                self._drag_last = p
                self.update()
                self.vr_changed.emit(self.vr)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            if self.vr_enabled:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            if self._press_pos is not None and not self._dragged:
                self.clicked.emit()
            self._press_pos = None
            self._drag_last = None
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e: QMouseEvent) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
        super().mouseDoubleClickEvent(e)

    def wheelEvent(self, e: QWheelEvent) -> None:
        pd, ad = e.pixelDelta(), e.angleDelta()
        steps = (pd.y() / 40.0) if not pd.isNull() else (ad.y() / 120.0)
        if steps == 0:
            return
        if self.vr_enabled:
            self.vr_zoom(math.pow(0.88, steps))
        else:
            self.wheel_scrolled.emit(1 if steps > 0 else -1)
        e.accept()

    def event(self, e: QEvent) -> bool:
        if e.type() == QEvent.Type.NativeGesture and self.vr_enabled:
            ge: QNativeGestureEvent = e  # type: ignore[assignment]
            if ge.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
                self.vr_zoom(1.0 / (1.0 + ge.value()))
                return True
        return super().event(e)
