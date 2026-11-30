"""운영체제 도움: 윈도우 셸 썸네일, 부모 프로세스 살아 있는지, 메모리 사용량.

윈도우 셸 썸네일(IShellItemImageFactory)은 탐색기가 쓰는 것과 같은 썸네일 캐시(thumbcache)를 쓴다.
한 번 탐색기에서 본 폴더는 즉시 나오고, 새 파일은 윈도우가 'COM Surrogate'(dllhost) 프로세스에서 만든다
(코덱 문제로 죽어도 우리 프로세스는 안전). 실패·미지원 형식이면 None → ffmpeg 로 만든다.
"""
from __future__ import annotations

import os
import sys
import threading

IS_WIN = sys.platform.startswith("win")

# SIIGBF 플래그
SIIGBF_BIGGERSIZEOK = 0x1
SIIGBF_THUMBNAILONLY = 0x8       # 아이콘으로 대신하지 않는다 (썸네일이 없으면 실패)
SIIGBF_INCACHEONLY = 0x10        # 캐시에 있는 것만 (파일을 읽지 않음 → 드라이브 파일도 내려받지 않음)

_tls = threading.local()
_api = None


def _load_api():
    """ctypes 함수 정의 (처음 한 번). 모든 핸들 인자·반환형을 지정해 64비트에서 값이 잘리지 않게 한다."""
    global _api
    if _api is not None:
        return _api
    import ctypes
    import uuid
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort),
                    ("Data4", ctypes.c_ubyte * 8)]

    class SIZE(ctypes.Structure):
        _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]

    class BITMAP(ctypes.Structure):
        _fields_ = [("bmType", ctypes.c_long), ("bmWidth", ctypes.c_long), ("bmHeight", ctypes.c_long),
                    ("bmWidthBytes", ctypes.c_long), ("bmPlanes", wintypes.WORD), ("bmBitsPixel", wintypes.WORD),
                    ("bmBits", ctypes.c_void_p)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                    ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    ole32 = ctypes.WinDLL("ole32")
    shell32 = ctypes.WinDLL("shell32")
    gdi32 = ctypes.WinDLL("gdi32")
    user32 = ctypes.WinDLL("user32")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    shell32.SHCreateItemFromParsingName.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(GUID),
                                                    ctypes.POINTER(ctypes.c_void_p)]
    shell32.SHCreateItemFromParsingName.restype = ctypes.c_long
    gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
    gdi32.GetObjectW.restype = ctypes.c_int
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                                ctypes.POINTER(BITMAPINFOHEADER), wintypes.UINT]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    _ = user32

    iid = GUID.from_buffer_copy(uuid.UUID("bcc18b79-ba16-442f-80c4-8a59c30c463b").bytes_le)  # IShellItemImageFactory
    get_image = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, SIZE, ctypes.c_int,
                                   ctypes.POINTER(wintypes.HBITMAP))
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    _api = dict(ctypes=ctypes, wintypes=wintypes, ole32=ole32, shell32=shell32, gdi32=gdi32, SIZE=SIZE,
                BITMAP=BITMAP, BMIH=BITMAPINFOHEADER, iid=iid, get_image=get_image, release=release)
    return _api


def _com_init(api) -> None:
    if not getattr(_tls, "com", False):
        api["ole32"].CoInitializeEx(None, 0x2)     # COINIT_APARTMENTTHREADED (셸 개체는 STA 기준)
        _tls.com = True


def shell_thumbnail_bgra(path: str, px: int, cache_only: bool = False) -> tuple[bytes, int, int, bool] | None:
    """윈도우 셸 썸네일 → (BGRA 바이트, 폭, 높이, 투명도 있음). 실패하면 None. 작업 스레드에서 부른다."""
    if not IS_WIN:
        return None
    api = _load_api()
    ctypes = api["ctypes"]
    _com_init(api)
    ptr = ctypes.c_void_p()
    hr = api["shell32"].SHCreateItemFromParsingName(os.path.abspath(path), None, ctypes.byref(api["iid"]),
                                                    ctypes.byref(ptr))
    if hr < 0 or not ptr.value:
        return None
    hbmp = api["wintypes"].HBITMAP()
    try:
        vtbl = ctypes.cast(ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        get_image = api["get_image"](vtbl[3])        # IUnknown 3개 다음: GetImage
        flags = SIIGBF_THUMBNAILONLY | SIIGBF_BIGGERSIZEOK | (SIIGBF_INCACHEONLY if cache_only else 0)
        hr = get_image(ptr, api["SIZE"](px, px), flags, ctypes.byref(hbmp))
        if hr < 0 or not hbmp.value:
            return None
        return _hbitmap_bytes(api, hbmp)
    finally:
        try:
            if hbmp.value:
                api["gdi32"].DeleteObject(hbmp)
        finally:
            vtbl = ctypes.cast(ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
            api["release"](vtbl[2])(ptr)


def _hbitmap_bytes(api, hbmp) -> tuple[bytes, int, int, bool] | None:
    ctypes = api["ctypes"]
    bm = api["BITMAP"]()
    if not api["gdi32"].GetObjectW(hbmp, ctypes.sizeof(bm), ctypes.byref(bm)):
        return None
    w, h = int(bm.bmWidth), abs(int(bm.bmHeight))
    if w <= 0 or h <= 0 or w > 4096 or h > 4096:
        return None
    bi = api["BMIH"]()
    bi.biSize = ctypes.sizeof(bi)
    bi.biWidth, bi.biHeight = w, -h            # 음수 = 위에서 아래로
    bi.biPlanes, bi.biBitCount, bi.biCompression = 1, 32, 0
    buf = ctypes.create_string_buffer(w * h * 4)
    hdc = api["gdi32"].CreateCompatibleDC(None)
    try:
        lines = api["gdi32"].GetDIBits(hdc, hbmp, 0, h, buf, ctypes.byref(bi), 0)
    finally:
        api["gdi32"].DeleteDC(hdc)
    if lines != h:
        return None
    raw = buf.raw
    alpha = max(raw[3::4]) > 0                 # 투명도 칸이 모두 0 이면 투명도 없는 그림
    return raw, w, h, alpha


# ---------------------------------------------------------------------- 부모 프로세스(플레이어)
class ParentWatch:
    """탐색기를 띄운 플레이어가 아직 살아 있는지. 윈도우는 시작할 때 핸들을 열어 둬 PID 재사용에도 안전."""

    def __init__(self, pid: int) -> None:
        self.pid = int(pid or 0)
        self._h = None
        if self.pid and IS_WIN:
            try:
                import ctypes
                k = ctypes.WinDLL("kernel32")
                k.OpenProcess.restype = ctypes.c_void_p
                k.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
                self._h = k.OpenProcess(0x00100000, 0, self.pid)       # SYNCHRONIZE
            except Exception:  # noqa: BLE001
                self._h = None

    def alive(self) -> bool:
        if not self.pid:
            return True
        if IS_WIN:
            if not self._h:
                return False
            try:
                import ctypes
                k = ctypes.WinDLL("kernel32")
                k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
                k.WaitForSingleObject.restype = ctypes.c_ulong
                return k.WaitForSingleObject(self._h, 0) != 0          # 0 = 끝남(WAIT_OBJECT_0)
            except Exception:  # noqa: BLE001
                return True
        if os.getppid() != self.pid:            # 부모가 끝나면 다른 프로세스(1번 등)가 부모가 된다
            return False
        try:
            os.kill(self.pid, 0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return True


def memory_mb() -> float:
    """지금 이 프로세스가 쓰는 메모리(MB, 작업 집합/RSS). 모르면 0."""
    try:
        if IS_WIN:
            import ctypes
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                            ("PeakPagefileUsage", ctypes.c_size_t)]
            pmc = PMC()
            pmc.cb = ctypes.sizeof(pmc)
            psapi = ctypes.WinDLL("psapi")
            k = ctypes.WinDLL("kernel32")
            k.GetCurrentProcess.restype = ctypes.c_void_p
            psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(PMC), wintypes.DWORD]
            if psapi.GetProcessMemoryInfo(k.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return pmc.WorkingSetSize / 1e6
            return 0.0
        if sys.platform == "darwin":
            import subprocess
            out = subprocess.run(["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True, text=True,
                                 timeout=3).stdout
            return float(out.strip() or 0) / 1024
        with open(f"/proc/{os.getpid()}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return float(line.split()[1]) / 1024
    except Exception:  # noqa: BLE001
        pass
    return 0.0
