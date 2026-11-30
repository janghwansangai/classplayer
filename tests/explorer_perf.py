"""플레이어가 영상을 재생하는 동안 '폴더' 버튼과 같은 길(ipc.ExplorerLauncher)로 통영상 탐색기를 띄워
폴더의 썸네일·장면을 만들게 하고, 플레이어의 버린 프레임·늦은 프레임·재생 시간을 잰다.

사용법: CLASSPLAYER_EXPLORER_SELFTEST=1 CLASSPLAYER_EXPLORER_SCROLL=1 CLASSPLAYER_EXPLORER_CACHE=/tmp/새캐시 \
        uv run python tests/explorer_perf.py <영상> <탐색기 폴더> <초> <with|without>
  미리 만들기(장면 넘김)까지 시험: SELFTEST 없이 CLASSPLAYER_EXPLORER_FORCE_ACTIVE=1 → 탐색기가 열린 채 계속 일함
  without = 탐색기 없이 같은 시간 (비교용). 탐색기 자가 점검 JSON(EXPLORER_SELFTEST ...)도 함께 출력된다.
2026-11-30 맥 M4 Pro: 4K HEVC 60Mbps 재생 + 300개 폴더 처음 열기·빠른 스크롤·장면·Space → 버린/늦은 프레임 0.
"""
import os, sys, time, subprocess
os.environ.setdefault("CLASSPLAYER_TEST_SETTINGS", "1")
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from classplayer import bootstrap
bootstrap.setup_library_paths()
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtWidgets import QApplication
from classplayer.app import MainWindow
video, folder, secs, mode = sys.argv[1], sys.argv[2], float(sys.argv[3]), sys.argv[4]
fmt = QSurfaceFormat(); fmt.setVersion(3, 3); fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
QSurfaceFormat.setDefaultFormat(fmt)
QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
app = QApplication(sys.argv)
win = MainWindow(); win.resize(1280, 800); win.show()
win.open_target(video)
P = win.player
st = {}
def start():
    st["t0"] = time.perf_counter(); st["pos0"] = P.property("time-pos", 0) or 0
    st["drop0"] = P.property("frame-drop-count", 0) or 0; st["late0"] = P.property("vo-delayed-frame-count", 0) or 0
    if mode == "with":
        from classplayer import ipc
        win._explorer = ipc.ExplorerLauncher(win)
        win._explorer.open(folder, "")     # 버튼과 같은 길 (기다리지 않음)
        print(f"launcher returned in {1000*(time.perf_counter()-st['t0']):.1f} ms", flush=True)
def ffcount():
    return len(subprocess.run(["pgrep", "-x", "ffmpeg"], capture_output=True, text=True).stdout.split())
peak = [0]
def sample():
    peak[0] = max(peak[0], ffcount())
t = QTimer(); t.setInterval(250); t.timeout.connect(sample); t.start()
def finish():
    wall = time.perf_counter() - st["t0"]
    pos = (P.property("time-pos", 0) or 0) - st["pos0"]
    print(f"RESULT mode={mode} wall={wall:.1f}s played={pos:.1f}s drops={(P.property('frame-drop-count',0) or 0)-st['drop0']} "
          f"late={(P.property('vo-delayed-frame-count',0) or 0)-st['late0']} hwdec={P.property('hwdec-current')} "
          f"peak_ffmpeg={peak[0]} explorer_alive={win._explorer is not None and win._explorer._proc is not None and win._explorer._proc.poll() is None}", flush=True)
    import time as _t
    for _ in range(100):
        if win._explorer is None or win._explorer._proc is not None: break
        _t.sleep(0.05)
    if win._explorer is not None and win._explorer._proc is not None:
        if not os.environ.get("CLASSPLAYER_EXPLORER_SELFTEST"):
            win._explorer._proc.terminate()      # 보통 모드 탐색기(미리 만들기 시험)는 여기서 끝낸다
        try: win._explorer._proc.wait(60)
        except Exception: win._explorer._proc.kill()
    app.quit()
QTimer.singleShot(3000, start)
QTimer.singleShot(int(3000 + secs * 1000), finish)
app.exec()
