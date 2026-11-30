"""통영상 탐색기의 화면 없는 부분: 폴더 읽기, 정렬, 캐시 이름, ffmpeg 명령. (단위 시험 대상)"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field

from classplayer.bootstrap import AUDIO_EXTENSIONS, VIDEO_EXTENSIONS

STRIP_FRAMES = 10          # 마우스 올림 미리보기 장면 수
# 만드는 순서: 처음·가운데·끝 → 그 사이 (2026-11-30 사용자 신고 "3~4컷만 첫 부분이 반복": 소니 4K 는 장면 하나에
# 약 0.25초라 10장에 1.1~1.5초 — 앞에서부터 만들면 마우스를 잠깐 올렸을 때 앞부분 몇 장만 돌았다)
STRIP_ORDER = (0, 5, 9, 2, 7, 4, 1, 8, 3, 6)
SUB_EXTS = (".srt", ".smi", ".ass", ".ssa", ".vtt", ".sub")
THUMB_PX = 320             # 썸네일·장면 그림 크기 (긴 변). 작은 그림이라 빨리 풀고 빨리 그린다
SKIP_DIRS = {"$recycle.bin", "system volume information", "node_modules", "__pycache__", "$windows.~ws", "$windows.~bt",
             "config.msi", "recovery"}


@dataclass(slots=True)
class Entry:
    name: str
    path: str
    is_dir: bool
    size: int = 0
    mtime: float = 0.0
    kind: str = ""          # "dir" | "video" | "audio"
    cloud: bool = False     # 아직 내려받지 않은 드라이브 파일 → 썸네일을 만들지 않는다 (재생과 다투지 않게)
    key: str = field(default="")

    def __post_init__(self) -> None:
        if not self.key and not self.is_dir:
            self.key = cache_key(self.path, self.size, self.mtime)


def classify(name: str) -> str:
    ext = os.path.splitext(name)[1].lower()
    if ext in VIDEO_EXTENSIONS:
        return "video"
    if ext in AUDIO_EXTENSIONS:
        return "audio"
    return ""


def cache_key(path: str, size: int, mtime: float) -> str:
    """파일이 바뀌면(크기·수정 시각) 다른 이름 → 낡은 썸네일을 쓰지 않는다."""
    return hashlib.sha1(f"{os.path.normcase(path)}|{size}|{mtime:.3f}".encode("utf-8", "surrogatepass")).hexdigest()[:20]


_NUM = re.compile(r"(\d+)")


def natural_key(name: str) -> tuple:
    """'2강' 이 '10강' 앞에 오는 정렬 (윈도우 탐색기와 같은 숫자 정렬)."""
    parts = _NUM.split(name.casefold())
    return tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts if p != "")


SORTS = ("name", "date", "size")


def sort_entries(entries: list[Entry], mode: str = "name") -> list[Entry]:
    """폴더 먼저, 그다음 파일. 이름(숫자 정렬) / 최근 수정 먼저 / 큰 파일 먼저."""
    dirs = sorted((e for e in entries if e.is_dir), key=lambda e: natural_key(e.name))
    files = [e for e in entries if not e.is_dir]
    if mode == "date":
        files.sort(key=lambda e: (-e.mtime, natural_key(e.name)))
    elif mode == "size":
        files.sort(key=lambda e: (-e.size, natural_key(e.name)))
    else:
        files.sort(key=lambda e: natural_key(e.name))
    return dirs + files


_SF_DATALESS = 0x40000000
_WIN_CLOUD_ATTRS = 0x1000 | 0x400000 | 0x40000     # OFFLINE | RECALL_ON_DATA_ACCESS | RECALL_ON_OPEN
_WIN_HIDDEN_ATTRS = 0x2 | 0x4                       # HIDDEN | SYSTEM
_MAC_HIDDEN = 0x8000                                # UF_HIDDEN (~/Library 등)


def is_cloud_stat(path: str, st: os.stat_result, platform: str = sys.platform) -> bool:
    """아직 이 컴퓨터에 내용이 없는(읽으면 인터넷에서 받아 오는) 파일인지. 크기와 상관없이 본다.

    bootstrap.is_cloud_file 은 8MB 미만이면 일반 파일로 보지만(재생 판단용), 탐색기는 작은 파일이라도
    수백 개를 ffmpeg 로 읽으면 전부 내려받게 되므로 더 엄격하게 본다.
    """
    if platform == "darwin":
        if getattr(st, "st_flags", 0) & _SF_DATALESS:
            return True
        return st.st_size >= (8 << 20) and getattr(st, "st_blocks", 0) * 512 < st.st_size * 0.5
    if platform.startswith("win"):
        if getattr(st, "st_file_attributes", 0) & _WIN_CLOUD_ATTRS:
            return True
        from classplayer.bootstrap import is_windows_drive_stream
        return is_windows_drive_stream(path, platform)
    return False


def is_hidden(name: str, st: os.stat_result | None) -> bool:
    if name.startswith(".") or name.startswith("~$"):
        return True
    if st is None:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & _WIN_HIDDEN_ATTRS or getattr(st, "st_flags", 0) & _MAC_HIDDEN)


def list_folder(folder: str) -> tuple[list[Entry], str]:
    """폴더 안의 하위 폴더와 영상·소리 파일. (항목들, 오류 글). 작업 스레드에서 부른다 (드라이브 폴더는 느릴 수 있음)."""
    out: list[Entry] = []
    try:
        it = os.scandir(folder)
    except OSError as e:
        return [], _err_text(e)
    with it:
        for d in it:
            try:
                name = d.name
                is_dir = d.is_dir()
                if is_dir:
                    st = d.stat()           # 윈도우는 폴더를 읽을 때 이미 받은 값이라 추가 비용 없음
                    if is_hidden(name, st) or name.casefold() in SKIP_DIRS:
                        continue
                    out.append(Entry(name, d.path, True, kind="dir"))
                    continue
                kind = classify(name)
                if not kind:
                    continue
                st = d.stat()
                if is_hidden(name, st):
                    continue
                out.append(Entry(name, d.path, False, st.st_size, st.st_mtime, kind, is_cloud_stat(d.path, st)))
            except OSError:
                continue
    return out, ""


def _err_text(e: OSError) -> str:
    if isinstance(e, PermissionError):
        return "이 폴더를 열 권한이 없습니다"
    if isinstance(e, FileNotFoundError):
        return "폴더가 없습니다 (옮겨졌거나 지워졌을 수 있습니다)"
    if isinstance(e, NotADirectoryError):
        return "폴더가 아닙니다"
    return f"폴더를 읽지 못했습니다: {e.strerror or e}"


# ---------------------------------------------------------------------- 시간·명령
def strip_times(duration: float, n: int = STRIP_FRAMES) -> list[float]:
    """미리보기 장면 시각: 영상을 n 칸으로 나눈 각 칸의 가운데 (처음 검은 화면·끝 자막을 피함)."""
    if duration <= 0:
        return [0.0]
    return [duration * (i + 0.5) / n for i in range(n)]


def thumb_time(duration: float) -> float:
    """썸네일 장면: 10% 지점 (처음 검은 화면·로고를 피하고, 긴 영상도 앞부분 내용)."""
    if duration <= 3:
        return 0.0
    return duration * 0.1


def frame_cmd(ffmpeg: str, path: str, t: float, out: str, px: int = THUMB_PX, fast: bool = True) -> list[str]:
    """한 장면을 작은 JPG 로. fast: t 바로 앞 키프레임 한 장만 풀기 (4K HEVC 도 맥 M4 에서 40~80ms).

    -threads 1: 한 장만 푸는 데는 여러 스레드가 빠르지 않고, 재생 중인 플레이어와 CPU 를 덜 다툰다.
    -skip_frame nokey + -noaccurate_seek: 키프레임 사이 장면을 풀지 않는다 (정확한 시각보다 속도).
    """
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-threads", "1"]
    if fast:
        cmd += ["-skip_frame", "nokey", "-noaccurate_seek"]
    cmd += ["-ss", f"{max(0.0, t):.3f}", "-i", path,
            # passthrough: t 앞 키프레임이 t 보다 이르면(키프레임 간격이 긴 영상) 시각 맞추기에서 버려져
            # 아무것도 안 쓰고 성공(0)으로 끝나는 문제를 막는다
            "-fps_mode", "passthrough",
            "-map", "0:v:0", "-an", "-sn", "-dn", "-frames:v", "1",
            "-vf", f"scale={px}:{px}:force_original_aspect_ratio=decrease:force_divisible_by=2",
            # 출력 쪽도 한 스레드: JPG 인코더가 여러 스레드로 시작하면 일부 영상(제한 범위 YUV)에서 열리지 않는다
            # (맥 ffmpeg 9 실측: 360 테스트 영상 20번 중 20번 실패 → 이 두 옵션으로 20번 모두 성공)
            "-threads", "1", "-strict", "unofficial", "-q:v", "5", "-f", "image2", "-y", out]
    return cmd


def probe_cmd(ffprobe: str, path: str) -> list[str]:
    return [ffprobe, "-v", "error", "-show_entries",
            "format=duration:stream=codec_type,codec_name,width,height:stream_tags=rotate:stream_side_data=rotation",
            "-of", "json", path]


def parse_probe(text: str) -> dict:
    """ffprobe JSON → {"dur", "w", "h", "codec", "audio"} (모르는 값은 빼거나 0)."""
    try:
        d = json.loads(text or "{}")
    except ValueError:
        return {}
    meta: dict = {}
    try:
        meta["dur"] = float(d.get("format", {}).get("duration") or 0)
    except (TypeError, ValueError):
        meta["dur"] = 0.0
    streams = d.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video" and s.get("width")), None)
    if v:
        w, h = int(v.get("width") or 0), int(v.get("height") or 0)
        rot = 0
        try:
            rot = int(float((v.get("tags") or {}).get("rotate") or 0))
        except (TypeError, ValueError):
            rot = 0
        for sd in v.get("side_data_list") or []:
            if "rotation" in sd:
                try:
                    rot = int(float(sd["rotation"]))
                except (TypeError, ValueError):
                    pass
        if abs(rot) % 180 == 90:
            w, h = h, w
        meta.update(w=w, h=h, codec=str(v.get("codec_name") or ""))
    meta["audio"] = any(s.get("codec_type") == "audio" for s in streams)
    return meta


def fmt_duration(sec: float) -> str:
    if not sec or sec <= 0:
        return ""
    s = int(round(sec))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_size(n: int) -> str:
    if n >= 1 << 30:
        return f"{n / (1 << 30):.1f}GB"
    if n >= 1 << 20:
        return f"{n / (1 << 20):.0f}MB"
    return f"{max(1, n // 1024)}KB"


def quality_label(w: int, h: int) -> str:
    """세로·가로 상관없이 짧은 변으로 화질 이름."""
    s = min(w, h) if w and h else 0
    if s >= 2000:
        return "4K"
    if s >= 1400:
        return "1440p"
    if s >= 1000:
        return "1080p"
    if s >= 700:
        return "720p"
    return f"{s}p" if s else ""


def parse_args(argv: list[str]) -> dict:
    """--explorer <폴더> [--select <파일>] [--parent <pid>] (실행 인자)."""
    out = {"folder": "", "select": "", "parent": 0}
    it = iter(argv)
    for a in it:
        if a == "--explorer":
            out["folder"] = next(it, "")
        elif a == "--select":
            out["select"] = next(it, "")
        elif a == "--parent":
            try:
                out["parent"] = int(next(it, "0"))
            except ValueError:
                out["parent"] = 0
        elif not out["folder"] and not a.startswith("--"):
            out["folder"] = a
    if out["folder"] and os.path.isfile(out["folder"]):          # 파일을 넘기면 그 폴더 + 그 파일 고르기
        out["select"] = out["select"] or out["folder"]
        out["folder"] = os.path.dirname(out["folder"])
    return out


# ---------------------------------------------------------------------- 이름 바꾸기
_BAD_CHARS = set('\\/:*?"<>|')     # 윈도우에서 못 쓰는 글자 (맥에서도 막는다: 드라이브로 윈도우와 주고받으므로)
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def check_new_name(name: str) -> str:
    """새 파일 이름이 맥·윈도우 모두에서 쓸 수 있는지. 괜찮으면 "", 아니면 이유."""
    if not name or not name.strip():
        return "이름이 비어 있습니다"
    if name in (".", ".."):
        return "쓸 수 없는 이름입니다"
    bad = sorted({c for c in name if c in _BAD_CHARS or ord(c) < 32})
    if bad:
        shown = " ".join(c if ord(c) >= 32 else "줄바꿈" for c in bad)
        return f"이름에 쓸 수 없는 글자가 있습니다: {shown}"
    if name != name.rstrip(" .") or name.startswith(" "):
        return "이름 앞뒤에 띄어쓰기나 점을 둘 수 없습니다"
    if os.path.splitext(name)[0].upper() in _WIN_RESERVED:
        return "윈도우에서 쓸 수 없는 이름입니다"
    if len(name.encode("utf-8")) > 240:
        return "이름이 너무 깁니다"
    return ""


def resolve_new_name(old_name: str, typed: str) -> tuple[str, bool]:
    """입력한 이름 → (실제 새 이름, 확장자를 바꾸는지).

    확장자를 지우거나 '1. 화산.수업' 처럼 영상 확장자가 아닌 끝말이면 원래 확장자를 붙인다
    (윈도우 탐색기에서 확장자를 숨긴 채 쓰는 선생님이 많다). 다른 영상 확장자를 쓰면 바꾸려는 것으로 본다.
    """
    typed = typed.strip()
    old_ext = os.path.splitext(old_name)[1]
    new_ext = os.path.splitext(typed)[1]
    if new_ext.lower() == old_ext.lower():
        return typed, False
    if new_ext and classify(typed):
        return typed, True
    return typed + old_ext, False


def sidecar_renames(folder: str, old_name: str, new_name: str) -> list[tuple[str, str]]:
    """함께 바꿀 자막 파일 [(옛 경로, 새 경로)]: '영상이름.srt', '영상이름.ko.srt' 처럼 영상 이름으로 시작하는 자막.
    (플레이어는 영상 이름이 들어간 자막을 저절로 불러오므로, 영상만 바꾸면 자막이 안 나온다)"""
    old_stem = os.path.splitext(old_name)[0]
    new_stem = os.path.splitext(new_name)[0]
    if old_stem == new_stem:
        return []
    out = []
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    for n in names:
        if not n.lower().endswith(SUB_EXTS) or not n.startswith(old_stem + "."):
            continue
        new_n = new_stem + n[len(old_stem):]
        if new_n not in names:
            out.append((os.path.join(folder, n), os.path.join(folder, new_n)))
    return out
