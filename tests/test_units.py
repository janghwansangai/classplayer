"""네트워크나 화면 없이 돌릴 수 있는 단위 테스트."""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from classplayer.youtube.common import is_url, is_youtube_url, youtube_video_id  # noqa: E402
from classplayer.vr.view import FOV_MAX, FOV_MIN, VrView  # noqa: E402


def test_youtube_id_forms():
    vid = "aqz-KE-bpKQ"
    assert youtube_video_id(f"https://www.youtube.com/watch?v={vid}&t=10s") == vid
    assert youtube_video_id(f"https://youtu.be/{vid}?si=abc") == vid
    assert youtube_video_id(f"https://www.youtube.com/shorts/{vid}") == vid
    assert youtube_video_id(f"https://m.youtube.com/live/{vid}") == vid
    assert youtube_video_id("https://www.youtube.com/playlist?list=PL123") is None
    assert youtube_video_id("https://example.com/watch?v=aqz-KE-bpKQ") is None
    assert youtube_video_id("/Users/me/영상.mp4") is None


def test_url_detection():
    assert is_url("https://www.youtube.com/watch?v=x")
    assert not is_url("/Users/me/video.mp4")
    assert is_youtube_url("https://youtu.be/aqz-KE-bpKQ")
    assert not is_youtube_url("https://vimeo.com/123")


def test_vr_zoom_guard_limits_magnification():
    v = VrView(max_magnification=3.0)
    view_w, tex_w = 1920, 3840            # FHD 화면, 4K 등장방형
    v.zoom(0.01, view_w, tex_w)           # 아주 세게 확대
    mag = v.compute_magnification(view_w, tex_w)
    assert mag <= 3.0 + 1e-6
    assert v.fov >= FOV_MIN


def test_vr_zoom_out_clamped():
    v = VrView()
    v.zoom(100.0, 1920, 3840)
    assert v.fov == FOV_MAX


def test_vr_magnification_math():
    v = VrView()
    v.fov = math.radians(90)
    # 8K 등장방형을 FHD 화면에서 90도로 보면 원본 1920픽셀 → 1:1
    assert abs(v.compute_magnification(1920, 7680) - 1.0) < 1e-6
    # 4K 는 2배 확대 상태
    assert abs(v.compute_magnification(1920, 3840) - 2.0) < 1e-6


def test_vr_eac_effective_width():
    v = VrView(projection="eac")
    assert abs(v.effective_full_width(3000) - 4000) < 1e-6
    v2 = VrView(stereo="sbs")
    assert abs(v2.effective_full_width(4000) - 2000) < 1e-6


def test_vr_rotate_wraps_and_clamps():
    v = VrView()
    v.rotate(math.radians(350), 0)
    assert -math.pi <= v.yaw <= math.pi
    v.rotate(0, math.radians(200))
    assert v.pitch <= math.radians(89) + 1e-9


def test_stitch_defaults_match_old_mapping():
    """보정값이 기본(190°, 중심, 회전 없음)이면 예전 듀얼 피쉬아이 계산과 같아야 한다."""
    import math
    from classplayer.vr.stitch import StitchParams, lens_uv, rot_matrix
    p = StitchParams()
    br = rot_matrix(0, 0, 0)
    for v in [(0.0, 0.0, 1.0), (0.5, 0.2, 0.8), (-0.3, -0.4, -0.86)]:
        n = math.sqrt(sum(c * c for c in v))
        v = tuple(c / n for c in v)
        pf, uf, pb, ub = lens_uv(v, p, br)
        front = v[2] >= 0
        z = abs(v[2]); x = v[0] if front else -v[0]
        phi = math.acos(z); th = math.atan2(v[1], x); r = phi / math.radians(95)
        cx = 0.75 if front else 0.25
        old = (cx + r * math.cos(th) * 0.25, 0.5 + r * math.sin(th) * 0.5)
        new = uf if front else ub
        assert abs(old[0] - new[0]) < 1e-9 and abs(old[1] - new[1]) < 1e-9


def test_stitch_params_json_roundtrip():
    from classplayer.vr.stitch import StitchParams
    p = StitchParams(fov_front=193.5, back_roll=1.25, c_back=(0.49, 0.51), swap=True)
    q = StitchParams.from_json(p.to_json())
    assert q == p


def test_playlist_order(tmp_path):
    _qt_app()
    from classplayer.library.playlist import PlaylistStore
    st = PlaylistStore(path=tmp_path / "pl.json")
    name = st.names()[0]
    for t in ("a.mp4", "b.mp4", "c.mp4"):
        st.add(name, t)
    assert st.start(name, 0).target == "a.mp4"
    assert st.next().target == "b.mp4"
    assert st.next().target == "c.mp4"
    assert st.next() is None            # 반복 끔: 끝
    st.set_options(repeat=True)
    st.start(name, 2)
    assert st.next().target == "a.mp4"  # 반복 켬: 처음으로
    assert st.prev().target == "c.mp4"
    st.move(name, 0, 1)
    assert [i.target for i in st.get(name).items] == ["b.mp4", "a.mp4", "c.mp4"]
    st2 = PlaylistStore(path=tmp_path / "pl.json")   # 다시 불러와도 남아 있다
    assert len(st2.get(name).items) == 3


def test_playlist_manage_and_m3u(tmp_path):
    _qt_app()
    from classplayer.library.playlist import PlaylistStore
    st = PlaylistStore(path=tmp_path / "pl.json")
    a = st.create("3학년 과학")
    st.add(a, str(tmp_path / "화산.mp4"), "화산과 지진")
    st.add(a, "https://www.youtube.com/watch?v=aqz-KE-bpKQ", "토끼 영상")
    b = st.duplicate(a)
    assert b == "3학년 과학 복사본" and len(st.get(b).items) == 2
    assert st.rename(b, "4학년 과학") == "4학년 과학"
    out = tmp_path / "목록.m3u8"
    assert st.export_m3u(a, str(out)) == 2
    st2 = PlaylistStore(path=tmp_path / "other.json")
    name, n = st2.import_m3u(str(out))
    assert name == "3학년 과학" and n == 2
    items = st2.get(name).items
    assert items[0].title == "화산과 지진" and items[0].target.endswith("화산.mp4")
    assert items[1].target.startswith("https://")
    st.delete("4학년 과학")
    assert "4학년 과학" not in st.names()


def test_choco_shim_detection(tmp_path):
    from classplayer.bootstrap import is_choco_shim
    shim = tmp_path / "ffmpeg.exe"
    shim.write_bytes(b"MZ" + b"\0" * 1000 + b"ShimGen generated shim - Chocolatey Shim" + b"\0" * 1000)
    real = tmp_path / "ffprobe.exe"
    real.write_bytes(b"MZ" + b"\0" * 5000)
    assert is_choco_shim(str(shim))
    assert not is_choco_shim(str(real))
    assert not is_choco_shim(str(tmp_path / "없음.exe"))


def test_sponsorblock_failure_keeps_download(tmp_path, monkeypatch):
    """SponsorBlock API 실패(학교망 인증서 등)가 미리 받기 전체를 실패시키지 않는다."""
    from yt_dlp.postprocessor.sponsorblock import SponsorBlockPP
    from yt_dlp.utils import PostProcessingError

    from classplayer.youtube.download import DownloadJob, DownloadRequest

    def boom(self, info):
        raise PostProcessingError("Unable to communicate with SponsorBlock API: [SSL: CERTIFICATE_VERIFY_FAILED]")

    monkeypatch.setattr(SponsorBlockPP, "run", boom)
    job = DownloadJob(DownloadRequest(url="https://www.youtube.com/watch?v=aqz-KE-bpKQ", out_dir=str(tmp_path)))
    logs = []
    job.log.connect(logs.append)
    ydl = job._open_ydl(job._build_opts())
    info = {"id": "x", "__files_to_move": {}}
    out = ydl.run_all_pps("after_filter", info)
    assert "__pending_error" not in out
    assert any("SponsorBlock" in m for m in logs)


def test_library_scan_rules(tmp_path):
    """타입스크립트 .ts·node_modules 는 빼고, 저장 폴더는 앱이 저장한 파일만."""
    from classplayer.library.library import is_downloaded_name, scan_folders
    lib, saved = tmp_path / "lib", tmp_path / "Downloads"
    (lib / "node_modules" / "x").mkdir(parents=True)
    (lib / "sub").mkdir()
    saved.mkdir()
    (lib / "index.d.ts").write_text("export declare const a: number;\n" * 30)
    (lib / "node_modules" / "x" / "clip.mp4").write_bytes(b"x")
    (lib / "sub" / "real.ts").write_bytes((b"\x47" + b"\0" * 187) * 4)
    (lib / "song.mp3").write_bytes(b"x")
    for n in ("random.mp4", "제목 [7mDDM0eBWR0].mp4", "강의 [녹화 00-10~00-40].mp4"):
        (saved / n).write_bytes(b"x")
    got = {Path(e.path).name: e.root for e in scan_folders([str(lib)], saved_folders=[str(saved)])}
    assert set(got) == {"real.ts", "song.mp3", "제목 [7mDDM0eBWR0].mp4", "강의 [녹화 00-10~00-40].mp4"}
    assert got["real.ts"] == str(lib)
    assert is_downloaded_name("제목 [7mDDM0eBWR0].mp4")
    assert not is_downloaded_name("강의 [녹화 00-10~00-40] [7mDDM0eBWR0].mp4")


def test_find_proxy_file(tmp_path):
    from classplayer.app import find_proxy_file
    for n in ("VID_20260410_010215_00_054.insv", "LRV_20260410_010215_01_054.lrv",
              "DJI_20260410094654_0003_D.OSV", "DJI_20260410094654_0003_D.LRF", "VID_20260410_001636_00_052.insv"):
        (tmp_path / n).write_bytes(b"")
    assert Path(find_proxy_file(str(tmp_path / "VID_20260410_010215_00_054.insv"))).name == "LRV_20260410_010215_01_054.lrv"
    assert Path(find_proxy_file(str(tmp_path / "DJI_20260410094654_0003_D.OSV"))).name == "DJI_20260410094654_0003_D.LRF"
    assert find_proxy_file(str(tmp_path / "VID_20260410_001636_00_052.insv")) is None


def test_dual_filter():
    from classplayer.player.mpv_widget import MpvWidget
    assert MpvWidget.dual_filter(False) == "[vid2][vid1]hstack[vo]"
    assert MpvWidget.dual_filter(True) == "[vid1][vid2]hstack[vo]"
    assert MpvWidget.dual_filter(False, 1920).startswith("[vid2]scale=1920:1920")


def test_autodownload_store(tmp_path):
    """받을 목록: 같은 영상 두 번 안 담기, 순서, 다시 받기, 저장·불러오기(받던 것은 대기로)."""
    from classplayer.library.autodownload import AutoDownloadStore
    p = tmp_path / "q.json"
    st = AutoDownloadStore(p)
    a, b, c = ("https://www.youtube.com/watch?v=aqz-KE-bpKQ", "https://youtu.be/eRsGyueVLvQ",
               "https://www.youtube.com/watch?v=7mDDM0eBWR0")
    assert st.add_many([(a, "A"), (b, "B"), (c, "C")], source="검색") == 3
    assert not st.add("https://youtu.be/aqz-KE-bpKQ?t=5")          # 같은 영상 ID
    assert not st.add("not a link")
    st.move_to_front(st.items[2])
    assert [i.title for i in st.items] == ["C", "A", "B"]
    st.items[0].status = "running"
    st.items[1].status, st.items[1].error = "failed", "x"
    st.save()
    st2 = AutoDownloadStore(p)
    assert [i.status for i in st2.items] == ["wait", "failed", "wait"]
    assert st2.add(a, "A")                                         # 실패했던 것을 다시 담으면 대기로
    assert st2.items[1].status == "wait" and st2.items[1].error == ""
    st2.items[0].status = "done"
    assert st2.clear_done() == 1 and len(st2.items) == 2


def test_playlist_replace_link(tmp_path):
    from classplayer.library.playlist import PlaylistStore
    st = PlaylistStore(tmp_path / "pl.json")
    name = st.create("과학")
    st.add(name, "https://www.youtube.com/watch?v=aqz-KE-bpKQ", "토끼")
    st.add(name, "/x/other.mp4")
    assert st.links(name) == [("https://www.youtube.com/watch?v=aqz-KE-bpKQ", "토끼")]
    assert st.replace_link(name, "https://youtu.be/aqz-KE-bpKQ", "/x/토끼 [aqz-KE-bpKQ].mp4") == 1
    assert st.links(name) == [] and st.has_target(name, "/x/토끼 [aqz-KE-bpKQ].mp4")


def test_autodownload_helpers():
    from classplayer.library.autodownload import explain_error, is_playlist_url, playlist_url
    assert is_playlist_url("https://www.youtube.com/playlist?list=PL123")
    assert is_playlist_url("https://www.youtube.com/watch?v=aqz-KE-bpKQ&list=PL123")
    assert not is_playlist_url("https://www.youtube.com/watch?v=aqz-KE-bpKQ")
    assert playlist_url("https://www.youtube.com/watch?v=x&list=PL123") == "https://www.youtube.com/playlist?list=PL123"
    assert "파이어폭스" in explain_error(Exception("Failed to decrypt with DPAPI"), "chrome")
    assert "전체 디스크" in explain_error(Exception("[Errno 1] Operation not permitted: Cookies.binarycookies"), "safari")
    assert "찾지 못했습니다" in explain_error(Exception("could not find chrome cookies database"), "chrome")
    assert "로그인" in explain_error(Exception("ERROR: The playlist does not exist."), "")


def test_update_apply(tmp_path):
    """윈도우 업데이트 바꿔 끼우기: 옛 앱이 안 끝나면 강제 종료 → 덮어쓰기 → 비켜 둔 파일 정리."""
    import subprocess
    import sys as _sys
    from classplayer import update_apply as ua
    inst, new = tmp_path / "inst", tmp_path / "new"
    (inst / "_internal").mkdir(parents=True)
    (new / "_internal" / "sub").mkdir(parents=True)
    (inst / "ClassPlayer.exe").write_text("old")
    (inst / "_internal" / "keep.txt").write_text("old-only")
    (inst / "_internal" / "x.dll.123.cpold").write_text("aside")
    (new / "ClassPlayer.exe").write_text("new")
    (new / "_internal" / "sub" / "mod.pyd").write_text("new")
    ua._log_file = tmp_path / "update.log"
    old = subprocess.Popen([_sys.executable, "-c", "import time; time.sleep(60)"])     # 끝나지 않는 '옛 앱'
    try:
        assert ua.pid_alive(old.pid)
        assert ua.apply(old.pid, inst, new, wait_s=1.0, launch=False)
        old.wait(timeout=5)
        assert not ua.pid_alive(old.pid)
    finally:
        if old.poll() is None:
            old.kill()
    assert (inst / "ClassPlayer.exe").read_text() == "new"
    assert (inst / "_internal" / "sub" / "mod.pyd").read_text() == "new"
    assert (inst / "_internal" / "keep.txt").exists()
    log = (tmp_path / "update.log").read_text(encoding="utf-8")
    assert "강제로 끝냄" in log and "파일 2개 바꿈" in log
    assert ua.cleanup_old_files(inst) == 1
    assert not ua.apply(0, inst, inst, wait_s=0, launch=False)          # 같은 폴더면 하지 않음
    env = ua.clean_env()
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1" and not any(k.startswith("_PYI_") for k in env)


def test_shortcut_text_per_os(monkeypatch):
    """툴팁·도움말의 단축키 표기: 맥은 ⌘·⇧, 윈도우는 Ctrl+·Shift+."""
    from classplayer import bootstrap
    s = "검색 (⌘⇧F) · 열기 (⌘O) · 이음새 (⇧⌘3) · 반복 (⌘T)"
    monkeypatch.setattr(bootstrap.sys, "platform", "win32")
    assert bootstrap.keys(s) == "검색 (Ctrl+Shift+F) · 열기 (Ctrl+O) · 이음새 (Ctrl+Shift+3) · 반복 (Ctrl+T)"
    monkeypatch.setattr(bootstrap.sys, "platform", "darwin")
    assert bootstrap.keys(s) == s


def test_hwdec_modes_per_os():
    """영상 풀기 방식: 윈도우 '자동'은 OpenGL 연동 없이 D3D11 복사, 맥은 그래픽 카드 직접 (2026-11-19)."""
    from classplayer.player.mpv_widget import HWDEC_MODES, hwdec_value, platform_options
    assert hwdec_value("auto", "win32") == "d3d11va-copy,auto-copy-safe"
    assert hwdec_value("dxva2", "win32").startswith("dxva2-copy")
    assert hwdec_value("direct", "win32") == "auto-safe"          # v0.6.1 까지의 방식
    assert hwdec_value("auto", "darwin") == "auto-safe"
    assert hwdec_value("dxva2", "darwin") == "auto-safe"          # 맥엔 없는 방식 → 기본
    assert all(hwdec_value("no", p) == "no" for p in ("win32", "darwin"))
    assert set(HWDEC_MODES) == {"auto", "direct", "dxva2", "no"}
    w = platform_options("win32")
    assert w["audio_buffer"] >= 0.5 and w["vd_lavc_dr"] == "no"
    assert platform_options("darwin") == {}


def test_preview_plan_heavy_video():
    """탐색 미리보기: 가벼운 영상만 만들고, 고화질(20Mbps 넘음)·2GB 넘는 영상은 재생이 끊기지 않게 만들지 않는다."""
    from classplayer.player.thumbnails import preview_plan
    assert preview_plan(80 * 2**20, 220.0)[0] == "scan"                 # 유튜브 1080p 3Mbps
    assert preview_plan(1_279_320_564, 174.7)[0] == "none"              # 소니 4K 56Mbps (C0039.MP4)
    assert preview_plan(11 * 2**30, 6000.0)[0] == "none"                # 11GB 360 원본
    assert preview_plan(300 * 2**20, 200.0)[0] == "scan"                # 휴대폰 1080p 약 12Mbps
    assert preview_plan(10 * 2**20, 0.0)[0] == "scan"


def test_cloud_reader_reads_seeks_and_retries(tmp_path, monkeypatch):
    """드라이브 읽기 장치: 순서대로·건너뛰어 읽어도 원본과 같고, 드라이브 '시간 초과'는 다시 읽어 넘긴다."""
    import errno
    import os as _os
    import random
    from classplayer.player import cloud_stream as cs
    monkeypatch.setattr(cs, "RETRY_DELAY", 0.01)
    data = random.Random(7).randbytes(1_300_000)
    f = tmp_path / "v.mp4"
    f.write_bytes(data)
    fails = {"n": 0}

    class Flaky:            # 세 번째 읽기마다 ETIMEDOUT (구글 드라이브 실측과 같은 오류)
        def __init__(self, p):
            self.f = open(p, "rb", buffering=0)
            self.k = 0

        def seek(self, o):
            return self.f.seek(o)

        def readinto(self, b):
            self.k += 1
            if self.k % 3 == 0:
                fails["n"] += 1
                raise OSError(errno.ETIMEDOUT, "Operation timed out")
            return self.f.readinto(b)

        def close(self):
            self.f.close()

    r = cs.CloudReader(str(f), chunk=64 * 1024, opener=Flaky)
    try:
        out = bytearray()
        while True:
            b = r.read_bytes(50_000)
            assert b is not None
            if not b:
                break
            out += b
        assert bytes(out) == data                      # 처음부터 끝까지 그대로
        assert r.seek(1_000_000) == 1_000_000
        assert r.read_bytes(10) == data[1_000_000:1_000_010]
        assert r.seek(5) == 5 and r.read_bytes(3) == data[5:8]   # 뒤로 건너뛰기
        assert fails["n"] > 0 and r.stats["retries"] >= fails["n"] and not r.stats["errors"]
        assert r.rate() > 0
        r.start_full()
        for _ in range(100):
            if r.fetched_fraction >= 1.0:
                break
            import time as _t
            _t.sleep(0.05)
        assert r.fetched_fraction == 1.0                # 끝까지 받아 두기
    finally:
        r.close()
    assert r.read_bytes(10) is None                     # 닫힌 뒤 읽기 = 오류 (mpv 에 -1)
    assert _os.path.exists(f)


def test_windows_google_drive_detection():
    """윈도우 구글 드라이브 가상 드라이브(G:\\내 드라이브\\…)는 드라이브 파일로 본다. 맥·다른 경로는 아님."""
    from classplayer.bootstrap import is_windows_drive_stream as w
    assert w(r"G:\내 드라이브\수업\영상.mp4", "win32", volume_label="")
    assert w(r"G:\My Drive\a.mp4", "win32", volume_label="")
    assert w(r"G:\공유 드라이브\6학년\a.mp4", "win32", volume_label="")
    assert w(r"H:\폴더\a.mp4", "win32", volume_label="Google Drive")
    assert not w(r"C:\Users\t\Videos\a.mp4", "win32", volume_label="Windows")
    assert not w(r"D:\내 드라이브.mp4", "win32", volume_label="")          # 맨 위 파일 이름은 아님
    assert not w(r"\\nas\share\내 드라이브\a.mp4", "win32", volume_label="")
    assert not w("/Users/t/내 드라이브/a.mp4", "darwin", volume_label="Google Drive")


def test_cloud_plan_choices():
    """드라이브 받는 방식: 가벼우면 그대로, 무거우면 통째로(맥) 또는 뒤에서 끝까지(윈도우), 긴 영상은 그대로+뒤에서."""
    from classplayer.player.cloud_stream import cloud_plan
    MB = 1e6
    assert cloud_plan(int(150 * MB), 600, 3 * MB, 12 * MB, True) == "stream"         # 2Mbps 수업 영상
    assert cloud_plan(int(1280 * MB), 175, 3 * MB, 16 * MB, True) == "fetch"         # 소니 4K 58Mbps (C0039)
    assert cloud_plan(int(1280 * MB), 175, 3 * MB, 16 * MB, False) == "stream_full"  # 같은 파일, 윈도우
    assert cloud_plan(int(127 * MB), 59, 2.4 * MB, 16 * MB, True) == "fetch"         # 짧은 빠듯한 영상: 8초면 끝
    assert cloud_plan(int(2600 * MB), 1000, 2.9 * MB, 12 * MB, True) == "stream_full"  # 긴 빠듯한 영상
    assert cloud_plan(0, 0, 3 * MB, 12 * MB, True) == "stream"


def test_display_sync_rules():
    """화면 박자 맞춤: 윈도우·맥 기본 켬(주사 시계), 화면 교체가 박자에 안 묶인 PC 면 저절로 끈다."""
    from classplayer.player.mpv_widget import display_sync_default, sync_trouble
    assert display_sync_default("win32") and display_sync_default("darwin") and not display_sync_default("linux")
    assert sync_trouble(60.0, 59.94, 0.03) == ""                       # 잘 되는 윈도우 60Hz
    assert sync_trouble(144.0, 143.9, 0.08) == ""
    assert "Hz" in sync_trouble(120.0, 109.5, 0.4)                       # 맥 실측 (교체가 박자에 안 묶임)
    assert "흔들림" in sync_trouble(60.0, 59.9, 0.6)
    assert sync_trouble(None, None, None) == ""                          # 아직 모름 → 그대로


def test_display_sync_slow_screen_guard():
    """그래픽 카드 없이 그리는 화면은 박자 맞춤을 처음부터 끄고, 재생이 끌려가면 1.5초 만에 끈다."""
    from classplayer.player.mpv_widget import is_software_gl, playback_too_slow
    assert is_software_gl("llvmpipe (LLVM 15.0.7, 256 bits) (OpenGL 4.5 (Core Profile) Mesa 23.1)")
    assert is_software_gl("GDI Generic (OpenGL 1.1.0)")
    assert is_software_gl("Microsoft Basic Render Driver")
    assert not is_software_gl("Intel(R) UHD Graphics 620 (OpenGL 4.6.0 - Build 31.0.101.2111)")
    assert not is_software_gl("Apple M4 Pro (OpenGL 4.1 Metal - 91.7)")
    assert playback_too_slow(0.3, 1.6)            # 윈도우 CI 실측: 6초에 1.1초 재생
    assert not playback_too_slow(1.55, 1.6)       # 정상
    assert not playback_too_slow(0.2, 1.0)        # 1.5초 전엔 판단하지 않음


# ---------------------------------------------------------------------- 통영상 탐색기
def test_explorer_natural_sort_and_order():
    """'2강' 이 '10강' 앞, 폴더가 먼저. 최근 수정순·큰 파일순."""
    from classplayer.explorer.core import Entry, sort_entries
    es = [Entry("10강.mp4", "/a/10강.mp4", False, 30, 3.0, "video"),
          Entry("2강.mp4", "/a/2강.mp4", False, 10, 1.0, "video"),
          Entry("자료", "/a/자료", True, kind="dir"),
          Entry("1강 도입.mp4", "/a/1강 도입.mp4", False, 20, 2.0, "video")]
    assert [e.name for e in sort_entries(es, "name")] == ["자료", "1강 도입.mp4", "2강.mp4", "10강.mp4"]
    assert [e.name for e in sort_entries(es, "date")][1:] == ["10강.mp4", "1강 도입.mp4", "2강.mp4"]
    assert [e.name for e in sort_entries(es, "size")][1:] == ["10강.mp4", "1강 도입.mp4", "2강.mp4"]


def test_explorer_cache_key_changes_with_file():
    from classplayer.explorer.core import Entry, cache_key
    a = cache_key("/v/수업.mp4", 100, 1.0)
    assert a == cache_key("/v/수업.mp4", 100, 1.0)
    assert a != cache_key("/v/수업.mp4", 101, 1.0) and a != cache_key("/v/수업.mp4", 100, 2.0)
    assert Entry("수업.mp4", "/v/수업.mp4", False, 100, 1.0, "video").key == a
    assert Entry("폴더", "/v/폴더", True).key == ""


def test_explorer_list_folder(tmp_path):
    """영상·소리·하위 폴더만, 숨김·시스템 폴더·다른 파일은 뺀다."""
    from classplayer.explorer.core import list_folder
    (tmp_path / "수업 1.mp4").write_bytes(b"x")
    (tmp_path / "노래.mp3").write_bytes(b"x")
    (tmp_path / "메모.txt").write_text("x")
    (tmp_path / ".숨김.mp4").write_bytes(b"x")
    (tmp_path / "하위").mkdir()
    (tmp_path / "node_modules").mkdir()
    (tmp_path / ".git").mkdir()
    entries, err = list_folder(str(tmp_path))
    assert err == ""
    got = sorted((e.name, e.kind) for e in entries)
    assert got == [("노래.mp3", "audio"), ("수업 1.mp4", "video"), ("하위", "dir")]
    assert all(not e.cloud for e in entries)
    _, err = list_folder(str(tmp_path / "없는 폴더"))
    assert "없습니다" in err


def test_explorer_cloud_detection_any_size():
    """탐색기는 작은 파일이라도 '아직 안 받은' 드라이브 파일이면 썸네일을 만들지 않는다 (전부 내려받게 되므로)."""
    from types import SimpleNamespace
    from classplayer.explorer.core import is_cloud_stat
    small_mac = SimpleNamespace(st_flags=0x40000000, st_size=3_000_000, st_blocks=0)
    assert is_cloud_stat("/x.mp4", small_mac, "darwin")
    local_mac = SimpleNamespace(st_flags=0, st_size=50_000_000, st_blocks=50_000_000 // 512)
    assert not is_cloud_stat("/x.mp4", local_mac, "darwin")
    win_offline = SimpleNamespace(st_file_attributes=0x400000, st_size=1000)
    assert is_cloud_stat("C:\\x.mp4", win_offline, "win32")
    win_drive = SimpleNamespace(st_file_attributes=0, st_size=1000)
    assert is_cloud_stat("G:\\내 드라이브\\수업\\x.mp4", win_drive, "win32")
    assert not is_cloud_stat("D:\\수업\\x.mp4", win_drive, "win32")


def test_explorer_frame_times_and_command():
    """장면 시각은 영상 안쪽, 명령은 키프레임 한 장만 빠르게 + 키프레임 간격이 긴 영상도 쓰게(passthrough)."""
    from classplayer.explorer.core import STRIP_FRAMES, frame_cmd, strip_times, thumb_time
    ts = strip_times(100.0)
    assert len(ts) == STRIP_FRAMES and 0 < ts[0] < ts[-1] < 100
    assert strip_times(0) == [0.0]
    assert thumb_time(2.0) == 0.0 and thumb_time(600.0) == 60.0
    cmd = frame_cmd("ffmpeg", "/v/a.mp4", 12.5, "/c/o.jpg")
    i_ss, i_in = cmd.index("-ss"), cmd.index("-i")
    assert i_ss < i_in and cmd[i_ss + 1] == "12.500"            # 입력 앞 -ss = 빠른 찾기
    assert "nokey" in cmd and "-noaccurate_seek" in cmd and "passthrough" in cmd
    assert cmd.count("-threads") == 2 and "unofficial" in cmd   # 디코더·인코더 모두 한 스레드
    slow = frame_cmd("ffmpeg", "/v/a.mp4", 12.5, "/c/o.jpg", fast=False)
    assert "nokey" not in slow and "-noaccurate_seek" not in slow


def test_explorer_probe_parse_and_labels():
    import json
    from classplayer.explorer.core import fmt_duration, parse_probe, quality_label
    j = {"format": {"duration": "3725.4"},
         "streams": [{"codec_type": "video", "codec_name": "hevc", "width": 3840, "height": 2160,
                      "side_data_list": [{"rotation": -90}]}, {"codec_type": "audio", "codec_name": "aac"}]}
    m = parse_probe(json.dumps(j))
    assert m["dur"] == 3725.4 and (m["w"], m["h"]) == (2160, 3840) and m["codec"] == "hevc" and m["audio"]
    assert parse_probe("not json") == {}
    assert fmt_duration(3725.4) == "1:02:05" and fmt_duration(65) == "1:05" and fmt_duration(0) == ""
    assert quality_label(3840, 2160) == "4K" and quality_label(1080, 1920) == "1080p" and quality_label(0, 0) == ""


def test_explorer_args(tmp_path):
    from classplayer.explorer.core import parse_args
    a = parse_args(["--explorer", "/v/폴더", "--select", "/v/폴더/a.mp4", "--parent", "123"])
    assert a == {"folder": "/v/폴더", "select": "/v/폴더/a.mp4", "parent": 123}
    f = tmp_path / "수업.mp4"
    f.write_bytes(b"x")
    b = parse_args(["--explorer", str(f)])                  # 파일을 넘기면 그 폴더 + 그 파일
    assert b["folder"] == str(tmp_path) and b["select"] == str(f)
    assert parse_args(["--explorer"])["folder"] == ""
    assert parse_args(["--explorer", "/x", "--parent", "abc"])["parent"] == 0


def test_explorer_ipc_names_and_command(monkeypatch):
    """탐색기 통로는 플레이어와 다르고, 시험 중엔 사용자의 탐색기와 섞이지 않는다. 띄우는 명령은 묶음/개발 실행 모두."""
    import sys as _sys
    from classplayer import ipc
    monkeypatch.delenv("CLASSPLAYER_TEST_SETTINGS", raising=False)
    real, real_player = ipc.explorer_name(), ipc.instance_name()
    monkeypatch.setenv("CLASSPLAYER_TEST_SETTINGS", "1")
    assert ipc.explorer_name() != real and ipc.explorer_name() != ipc.instance_name()
    assert ipc.instance_name() != real_player          # 시험이 사용자가 켜 둔 플레이어에 말을 걸지 않게
    monkeypatch.setattr(_sys, "frozen", True, raising=False)
    assert ipc.self_command("--explorer", "D:\\수업") == [_sys.executable, "--explorer", "D:\\수업"]
    monkeypatch.setattr(_sys, "frozen", False, raising=False)
    assert ipc.self_command("a.mp4")[1:] == ["-m", "classplayer", "a.mp4"]


def test_explorer_strip_order_spreads_whole_video():
    """장면은 처음·가운데·끝부터 (일부만 만들어져도 영상 전체가 보이게). 2026-11-30 '3~4컷만 첫 부분' 신고."""
    from classplayer.explorer.core import STRIP_FRAMES, STRIP_ORDER, strip_times
    assert sorted(STRIP_ORDER) == list(range(STRIP_FRAMES))
    ts = strip_times(100.0)
    first3 = sorted(ts[i] for i in STRIP_ORDER[:3])
    assert first3[0] < 10 and 40 < first3[1] < 60 and first3[2] > 90


def test_explorer_rename_rules():
    """맥·윈도우 모두에서 되는 이름만, 확장자를 지우면 원래 확장자를 붙인다."""
    from classplayer.explorer.core import check_new_name, resolve_new_name
    assert check_new_name("1강 화산과 지진 (도입).mp4") == ""
    for bad in ("", "  ", "a:b.mp4", "a/b.mp4", 'a"b.mp4', "a?.mp4", "con.mp4", "LPT1.mov", "끝점.", " 앞칸.mp4",
                "줄\nmp4", "가" * 100 + ".mp4"):
        assert check_new_name(bad), bad
    assert resolve_new_name("C0101.MP4", "화산 수업") == ("화산 수업.MP4", False)
    assert resolve_new_name("C0101.MP4", "화산 수업.mp4") == ("화산 수업.mp4", False)       # 대소문자만 다름
    assert resolve_new_name("a.mp4", "1. 화산.수업") == ("1. 화산.수업.mp4", False)       # 영상 확장자가 아닌 끝말
    assert resolve_new_name("a.mp4", "a.mov") == ("a.mov", True)                       # 확장자 바꾸기 → 물어봄


def test_explorer_rename_sidecar_subtitles(tmp_path):
    from classplayer.explorer.core import sidecar_renames
    for n in ("수업.mp4", "수업.srt", "수업.ko.srt", "수업 2.srt", "수업.txt", "새 이름.srt"):
        (tmp_path / n).write_text("x")
    got = sorted((p.rsplit("/", 1)[-1].rsplit("\\", 1)[-1], q.rsplit("/", 1)[-1].rsplit("\\", 1)[-1])
                 for p, q in sidecar_renames(str(tmp_path), "수업.mp4", "새 이름.mp4"))
    # '수업 2.srt' 는 다른 영상, '수업.txt' 는 자막 아님, '새 이름.srt' 는 이미 있어 덮어쓰지 않음
    assert got == [("수업.ko.srt", "새 이름.ko.srt")]


def test_playlist_replace_path(tmp_path):
    from classplayer.library.playlist import PlaylistStore
    st = PlaylistStore(path=tmp_path / "pl.json")
    a = st.names()[0]
    old = str(tmp_path / "C0101.MP4")
    st.add(a, old, "")
    st.add(a, "https://youtu.be/aqz-KE-bpKQ", "링크")
    assert st.replace_path(old, str(tmp_path / "화산 수업.MP4")) == 1
    st2 = PlaylistStore(path=tmp_path / "pl.json")
    assert [i.target for i in st2.get(a).items][0].endswith("화산 수업.MP4")
    assert st2.replace_path(old, "x") == 0


def test_mp3_recording_keeps_high_frequencies(tmp_path):
    """2026-12-19 '녹음이 먹먹하다': 고정 192k 는 LAME 가 16kHz 위를 잘랐다 → V0(-q:a 0)."""
    from classplayer.record import LocalRecordRequest, build_ffmpeg_cmd
    from classplayer.youtube.download import DownloadJob, DownloadRequest

    r = LocalRecordRequest(src="/tmp/a.mp4", out_dir=str(tmp_path), title="t", audio=True)
    out, fmt = r.output_path()
    cmd = build_ffmpeg_cmd(r, out, fmt)
    i = cmd.index("libmp3lame")
    assert cmd[i + 1:i + 3] == ["-q:a", "0"] and "192k" not in cmd
    opts = DownloadJob(DownloadRequest(url="https://youtu.be/x", out_dir=str(tmp_path), preset="audio"))._build_opts()
    pp = [p for p in opts["postprocessors"] if p["key"] == "FFmpegExtractAudio"][0]
    assert pp["preferredcodec"] == "mp3" and pp["preferredquality"] == "0"


def _yt_fmt(fid, kind, at=0.0, abr=0.0, height=0, tbr=0.0):
    f = {"format_id": fid, "url": f"https://x.googlevideo.com/videoplayback?itag={fid}", "available_at": at,
         "vcodec": "vp9" if kind == "v" else "none", "acodec": "opus" if kind == "a" else "none",
         "abr": abr or None, "height": height or None, "tbr": tbr or abr or None}
    return f


def test_youtube_held_audio_replaced_then_upgraded():
    """2026-12-19 '유튜브 소리 안 나옴': 유튜브가 광고 길이만큼 소리 주소를 막아 둠(available_at).
    지금 열리는 소리로 먼저 틀고, 원래 소리는 풀리면 바꿔 낀다."""
    from classplayer.youtube.stream import ready_formats, resolve_info

    now = 1000.0
    v616 = _yt_fmt("616", "v", at=now - 2, height=1080, tbr=2800)
    a139 = _yt_fmt("139", "a", at=now - 2, abr=49)
    a251 = _yt_fmt("251", "a", at=now + 5, abr=129)
    a140 = _yt_fmt("140", "a", at=now + 5, abr=129)
    info = {"id": "abc", "title": "t", "formats": [a139, a140, a251, v616], "requested_formats": [v616, a251]}
    out, later = ready_formats(info, [v616, a251], now=now)
    assert [f["format_id"] for f in out] == ["616", "139"] and later is a251
    # 모두 열려 있으면 그대로
    assert ready_formats(info, [v616, a139], now=now) == ([v616, a139], None)
    # 지금 열리는 소리가 없으면 원래 것을 두고 기다리게 한다
    info2 = {"formats": [a251, v616]}
    out2, later2 = ready_formats(info2, [v616, a251], now=now)
    assert out2 == [v616, a251] and later2 is None
    # 막힌 영상은 지금 열리는 같은 높이 이하 영상으로
    v248 = _yt_fmt("248", "v", at=now + 5, height=1080, tbr=430)
    v232 = _yt_fmt("232", "v", at=now - 2, height=720, tbr=280)
    out3, _ = ready_formats({"formats": [v232, v248, a139]}, [v248, a139], now=now)
    assert [f["format_id"] for f in out3] == ["232", "139"]

    import time as _t
    real = _t.time()
    for f in (v616, a139):
        f["available_at"] = real - 2
    for f in (a251, a140):
        f["available_at"] = real + 5
    rs = resolve_info(info, "https://youtu.be/abc")
    assert "itag=139" in rs.audio_url and "itag=251" in rs.audio_later
    assert rs.audio_later_at > real and rs.available_at < real


# ---------------------------------------------------------------- 재생 품질·화면 박자 (2026-12-24)
def test_quality_tiers_set_the_same_options():
    from classplayer.player.quality import QUALITY_MODES, TIER_OPTIONS, TIERS
    keys = {frozenset(v) for v in TIER_OPTIONS.values()}
    assert len(keys) == 1                       # 단계를 오가도 앞 단계의 값이 남지 않는다
    assert set(TIERS) == set(TIER_OPTIONS) == set(QUALITY_MODES) - {"auto"}


def test_quality_starting_tier_by_gpu():
    from classplayer.player.quality import starting_tier
    assert starting_tier("Apple M4 Pro (OpenGL 4.1 Metal)", False) == "high"
    assert starting_tier("Intel(R) UHD Graphics 620 (OpenGL 4.6)", False) == "balanced"
    assert starting_tier("", False) == "balanced"
    assert starting_tier("llvmpipe", True) == "fast"


def test_quality_judged_by_measured_cost():
    from classplayer.player.quality import judge_tier
    assert judge_tier("high", 3.0, 33.3) == "high"
    assert judge_tier("high", 24.0, 33.3) == "balanced"         # 버거우면 낮춤
    assert judge_tier("high", 8.0, 16.7) == "high"              # 빠른 카드도 한가하면 속도를 낮춰 길게 나온다
    assert judge_tier("balanced", 1.0, 33.3) == "high"          # 여유가 많으면 올림
    assert judge_tier("balanced", 1.0, 33.3, drops=6) == "fast"
    assert judge_tier("fast", 30.0, 16.7) == "fast"             # 더 낮출 곳이 없음


def test_quality_load_class():
    from classplayer.player.quality import load_class
    assert load_class(1920, 1080, 60) == "normal"
    assert load_class(3840, 2160, 29.97) == "normal"
    assert load_class(3840, 2160, 59.94) == "heavy"
    assert load_class(7680, 3840, 30) == "heavy"


def test_auto_stream_height():
    from classplayer.player.quality import auto_height, blend_rate, lower_height
    assert auto_height(0, 2160) == 1080                 # 아직 속도를 모름
    assert auto_height(100, 1964) == 2160               # 맥북 레티나
    assert auto_height(100, 1080) == 1080               # 화면보다 큰 화질은 받지 않음
    assert auto_height(12, 2160) == 1080
    assert auto_height(5, 1080) == 720
    assert auto_height(1, 1080) == 480
    assert lower_height(1080) == 720 and lower_height(480) == 0
    assert blend_rate(0, 30) == 30 and blend_rate(50, 0) == 50
    assert 50 - blend_rate(50, 10) > blend_rate(10, 50) - 10 - 20       # 느려진 것을 더 빨리 믿는다


def test_measured_display_rate_ignores_missed_ticks():
    from classplayer.player.vsync import measured_rate
    t, times = 0.0, []
    for i in range(60):
        t += (2 if i in (10, 30) else 1) / 59.94
        times.append(t)
    assert abs(measured_rate(times) - 59.94) < 0.01
    assert measured_rate(times[:5]) == 0.0


def test_clock_stops_calling_after_close():
    import time
    from classplayer.player.vsync import DisplayClock

    class Fake(DisplayClock):
        def start(self):
            self.running = True
            return True
    n = []
    c = Fake(lambda: n.append(1))
    c.start()
    c._tick()
    c.close()
    c._tick()
    assert n == [1] and time


def test_stream_cache_auto_uses_lower_saved_height(tmp_path, monkeypatch):
    from classplayer.youtube import stream as st
    monkeypatch.setattr(st.QStandardPaths, "writableLocation", lambda *_a: str(tmp_path))
    r = st.StreamResolver(None, 1080)
    rs = st.ResolvedStream(url="u", video_url="https://x/y?expire=9999999999", height=1080)
    r._store(("u", 1080), rs)
    r.max_height = 2160
    assert r.cached("u") is None
    r.auto = True
    assert r.cached("u").height == 1080          # 수업 전에 열어 둔 영상은 자동 화질이 올라가도 바로 열린다
    r.forget("u")
    assert r.cached("u") is None


def test_command_thread_keeps_order_and_survives_errors():
    """mpv 명령 스레드: 시킨 차례대로 하고, 하나가 실패해도 다음 일을 하며, 닫은 뒤에는 아무것도 안 한다."""
    from classplayer.player.commands import CommandThread
    errors, done = [], []
    t = CommandThread(errors.append)
    for i in range(50):
        t.do(lambda i=i: done.append(i))
    t.do(lambda: 1 / 0)
    t.do(lambda: 1 / 0, quiet=True)
    t.do(lambda: done.append("끝"))
    assert t.flush()
    assert done == [*range(50), "끝"]
    assert len(errors) == 1 and isinstance(errors[0], ZeroDivisionError)
    t.close()
    t.do(lambda: done.append("닫은 뒤"))
    assert not t.flush(0.05) and done[-1] == "끝"


def test_playlist_move_to_keeps_playing_item(tmp_path):
    from classplayer.library.playlist import PlaylistStore

    s = PlaylistStore(path=tmp_path / "p.json")
    name = s.names()[0]
    for x in "abcd":
        s.add(name, f"/v/{x}.mp4")
    s.start(name, 1)                                   # b 를 재생 중
    s.move_to(name, 3, 0)                              # d 를 맨 앞으로
    assert [Path(i.target).stem for i in s.get(name).items] == ["d", "a", "b", "c"]
    assert s.index == 2                                # 재생 중 표시는 b 를 따라간다
    s.move_to(name, 2, 99)                             # 끝을 넘으면 맨 뒤
    assert [Path(i.target).stem for i in s.get(name).items] == ["d", "a", "c", "b"] and s.index == 3
    assert s.move_to(name, 7, 0) == 7                  # 없는 줄이면 그대로


def test_library_titles_and_path_key():
    import unicodedata

    from classplayer.library.library import clean_title, path_key

    assert clean_title("강낭콩이 자라는 30일 [aBcDeFgHiJk].mp4") == "강낭콩이 자라는 30일"
    assert clean_title("독도의 사계절 [녹화 00-10~00-30].mp4") == "독도의 사계절 [녹화 00-10~00-30]"
    assert clean_title("3.5배 확대.mp4") == "3.5배 확대"
    assert clean_title("[aBcDeFgHiJk].mp4")             # 제목이 비면 파일 이름이라도
    a = "/영상/과학.mp4"
    assert path_key(unicodedata.normalize("NFD", a)) == path_key(a) == path_key("/영상/./과학.mp4")


def test_get_settings_summary():
    from types import SimpleNamespace

    from classplayer.ui.get_panel import settings_summary

    s = SimpleNamespace(download_preset="mp4_1080", download_subtitles=True, download_dir="/v")
    assert "1080p" in settings_summary(s) and "자막 포함" in settings_summary(s)
    s.download_preset = "audio"
    assert "자막" not in settings_summary(s)            # 소리만 받을 때는 자막이 없다


def test_clock_notices_when_ticks_stop():
    import time

    from classplayer.player.vsync import DisplayClock

    c = DisplayClock(lambda: None)
    assert not c.stalled()                             # 꺼져 있으면 끊긴 것이 아니다
    c.running = True
    c._t_start = time.perf_counter()
    c._tick()
    assert not c.stalled()
    time.sleep(0.05)
    assert c.stalled(0.03)                             # 모니터가 꺼졌다 켜져 신호가 멈춘 경우


def test_quality_one_busy_moment_is_not_remembered():
    from classplayer.player.quality import LIMIT_DAYS, remember_tier

    m: dict[str, str] = {}
    assert remember_tier(m, "g|normal", "high", "balanced", 100) == "high"      # 한 번 버거움: 다음 영상은 다시 최고 화질
    assert remember_tier(m, "g|normal", "high", "high", 100) == "high"          # 괜찮았으면 센 것을 지운다
    for _ in range(2):
        assert remember_tier(m, "g|normal", "high", "balanced", 100) == "high"
    assert remember_tier(m, "g|normal", "high", "balanced", 100) == "balanced"  # 세 번 잇달아 버거우면 낮춰 기억
    assert remember_tier(m, "g|normal", "balanced", "high", 101) == "balanced"  # 얼마 동안은 다시 올리지 않고
    assert remember_tier(m, "g|normal", "balanced", "high", 100 + LIMIT_DAYS) == "high"   # 한 달 뒤 다시 해 본다
    # 예전 시험판이 남긴 기억('|최고')에 묶이지 않는다
    old = {"g|normal": "fast", "g|normal|최고": "fast"}
    assert remember_tier(old, "g|normal", "fast", "balanced", 100) == "balanced"
    assert remember_tier(old, "g|normal", "balanced", "high", 100) == "high"


def _qt_app():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _spin(app, until, secs: float = 5.0) -> bool:
    import time
    end = time.monotonic() + secs
    while time.monotonic() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.005)
    return False


def test_library_does_not_wait_for_a_blocked_folder(tmp_path, monkeypatch):
    """맥이 '폴더 접근 허용' 을 묻는 동안(폴더 열기가 돌아오지 않음)에도 창은 바로 만들어져야 한다."""
    import threading
    import time
    from classplayer.library import library as L
    app = _qt_app()
    a, b = tmp_path / "가", tmp_path / "나"
    a.mkdir()
    b.mkdir()
    (a / "하나.mp4").write_bytes(b"0")
    (b / "둘.mp4").write_bytes(b"0")
    allow, calls, real = threading.Event(), [], L.scan_folders

    def blocked(folders, **kw):
        calls.append(list(folders))
        if str(a) in folders:
            allow.wait(20)
        return real(folders, **kw)
    monkeypatch.setattr(L, "scan_folders", blocked)
    t = time.monotonic()
    p = L.LibraryPanel([str(a)])
    for _ in range(5):
        p.rescan()                                  # 기다리는 동안 앱을 오가도 쌓이지 않는다
    assert time.monotonic() - t < 3
    assert p._watcher.directories() == [] and not p._scanned       # 아직 폴더를 열지 않았다
    assert _spin(app, lambda: len(calls) == 1)
    # 막힌 폴더를 빼고 다른 폴더를 넣으면 기다리지 않고 바로 보인다
    p.remove_folder(str(a), confirm=False)
    p.add_folder(str(b))
    assert _spin(app, lambda: [e.name for e in p._entries] == ["둘.mp4"])
    assert p._watcher.directories() == [str(b)]
    allow.set()                                     # 늦게 온 옛 결과는 버린다
    _spin(app, lambda: False, 0.3)
    assert [e.name for e in p._entries] == ["둘.mp4"] and p._watcher.directories() == [str(b)]


def test_library_notices_files_added_while_scanning(tmp_path, monkeypatch):
    from classplayer.library import library as L
    app = _qt_app()
    (tmp_path / "하나.mp4").write_bytes(b"0")
    real, n = L.scan_folders, []

    def scan(folders, **kw):
        out = real(folders, **kw)
        n.append(1)
        if len(n) == 1:
            (tmp_path / "둘.mp4").write_bytes(b"0")     # 훑은 뒤, 감시를 걸기 전에 생긴 파일
        if len(n) == 2:
            raise RuntimeError("시험")                  # 뜻밖의 오류가 나도 다음 훑기는 된다
        return out
    monkeypatch.setattr(L, "scan_folders", scan)
    monkeypatch.setattr("threading.excepthook", lambda *_: None)
    p = L.LibraryPanel([str(tmp_path)])
    p._rescan_timer.setInterval(50)
    assert _spin(app, lambda: len(n) >= 2 and p._scan_busy is None)
    assert [e.name for e in p._entries] == ["하나.mp4"]
    (tmp_path / "셋.mp4").write_bytes(b"0")             # 감시가 걸려 있어 저절로 다시 훑는다
    assert _spin(app, lambda: len(p._entries) == 3, 8)


def test_explorer_watches_only_after_listing(tmp_path, monkeypatch):
    import inspect
    from classplayer.explorer import window as W
    src = inspect.getsource(W.ExplorerWindow.navigate)
    assert "self._watch(" not in src and "self.lister.list(" in src       # 감시는 목록을 불러온 뒤(_on_listed)
    assert W._mtime(str(tmp_path)) > 0 and W._mtime(str(tmp_path / "없음")) == 0
