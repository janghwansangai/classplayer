"""QSettings 기반 사용자 설정."""
from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths


class Settings:
    def __init__(self) -> None:
        # 시험 스크립트는 CLASSPLAYER_TEST_SETTINGS=1 로 띄워 사용자 설정(다운로드 폴더 등)을 건드리지 않는다
        app = "ClassPlayerTest" if os.environ.get("CLASSPLAYER_TEST_SETTINGS") else "ClassPlayer"
        self.q = QSettings("ClassPlayer", app)

    # --- 라이브러리 ---
    @property
    def library_folders(self) -> list[str]:
        v = self.q.value("library/folders", [])
        if isinstance(v, str):
            v = [v]
        return [str(x) for x in (v or [])]

    @library_folders.setter
    def library_folders(self, folders: list[str]) -> None:
        self.q.setValue("library/folders", list(dict.fromkeys(folders)))

    # --- 다운로드 ---
    @property
    def download_dir(self) -> str:
        default = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MoviesLocation) or str(Path.home())
        return str(self.q.value("download/dir", str(Path(default) / "ClassPlayer")))

    @download_dir.setter
    def download_dir(self, d: str) -> None:
        self.q.setValue("download/dir", d)

    @property
    def download_preset(self) -> str:
        return str(self.q.value("download/preset", "mp4_1080"))

    @download_preset.setter
    def download_preset(self, p: str) -> None:
        self.q.setValue("download/preset", p)

    @property
    def download_subtitles(self) -> bool:
        return self.q.value("download/subtitles", True, type=bool)

    @download_subtitles.setter
    def download_subtitles(self, v: bool) -> None:
        self.q.setValue("download/subtitles", bool(v))

    @property
    def download_remove_sponsors(self) -> bool:
        return self.q.value("download/remove_sponsors", True, type=bool)

    @download_remove_sponsors.setter
    def download_remove_sponsors(self, v: bool) -> None:
        self.q.setValue("download/remove_sponsors", bool(v))

    # --- 자동 받기 ---
    @property
    def auto_pause_streaming(self) -> bool:
        """유튜브(링크) 재생 중에는 자동 받기를 쉰다 (수업 화면이 끊기지 않게)."""
        return self.q.value("auto/pause_streaming", True, type=bool)

    @auto_pause_streaming.setter
    def auto_pause_streaming(self, v: bool) -> None:
        self.q.setValue("auto/pause_streaming", bool(v))

    # --- 스트리밍 ---
    @property
    def stream_max_height(self) -> int:
        """유튜브 최대 화질. 0 = 자동 (인터넷 속도와 화면 크기에 맞춤, player.quality.auto_height)."""
        return int(self.q.value("stream/max_height", 0))

    @stream_max_height.setter
    def stream_max_height(self, h: int) -> None:
        self.q.setValue("stream/max_height", int(h))

    @property
    def net_mbps(self) -> float:
        """유튜브를 볼 때 잰 인터넷 속도 (Mbps, 0 = 아직 모름)."""
        return float(self.q.value("stream/net_mbps", 0.0) or 0.0)

    @net_mbps.setter
    def net_mbps(self, v: float) -> None:
        self.q.setValue("stream/net_mbps", round(float(v), 1))

    @property
    def sponsorblock_categories(self) -> list[str]:
        v = self.q.value("stream/sponsorblock", ["sponsor", "selfpromo", "interaction"])
        if isinstance(v, str):
            v = [v]
        return [str(x) for x in (v or [])]

    # --- 360도 ---
    @property
    def vr_max_magnification(self) -> float:
        return float(self.q.value("vr/max_magnification", 3.0))

    @vr_max_magnification.setter
    def vr_max_magnification(self, v: float) -> None:
        self.q.setValue("vr/max_magnification", float(v))

    @property
    def vr_hq(self) -> bool:
        return self.q.value("vr/hq", True, type=bool)

    @vr_hq.setter
    def vr_hq(self, v: bool) -> None:
        self.q.setValue("vr/hq", bool(v))

    # --- 캡처 / 소리 ---
    @property
    def capture_dir(self) -> str:
        default = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation) or str(Path.home())
        return str(self.q.value("capture/dir", str(Path(default) / "ClassPlayer 캡처")))

    @capture_dir.setter
    def capture_dir(self, d: str) -> None:
        self.q.setValue("capture/dir", d)

    @property
    def audio_device(self) -> str:
        return str(self.q.value("audio/device", "auto"))

    @audio_device.setter
    def audio_device(self, d: str) -> None:
        self.q.setValue("audio/device", d)

    @property
    def hwdec_mode(self) -> str:
        """영상 풀기 방식: auto / direct / dxva2 / no (player.mpv_widget.HWDEC_MODES)."""
        return str(self.q.value("play/hwdec", "auto"))

    @hwdec_mode.setter
    def hwdec_mode(self, mode: str) -> None:
        self.q.setValue("play/hwdec", mode)

    @property
    def play_quality(self) -> str:
        """재생 품질: auto / high / balanced / fast (player.quality.QUALITY_MODES)."""
        return str(self.q.value("play/quality", "auto"))

    @play_quality.setter
    def play_quality(self, mode: str) -> None:
        self.q.setValue("play/quality", mode)

    @property
    def quality_memory(self) -> dict[str, str]:
        """'자동'이 재 본 결과: "그래픽 카드|영상 무게" → 알맞은 단계."""
        try:
            d = json.loads(str(self.q.value("play/quality_memory", "") or "{}"))
            return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}
        except ValueError:
            return {}

    @quality_memory.setter
    def quality_memory(self, d: dict[str, str]) -> None:
        self.q.setValue("play/quality_memory", json.dumps(d, ensure_ascii=False))

    @property
    def display_sync(self) -> bool:
        """화면 박자 맞춤 (부드러운 재생). 기본: 켬 (player.mpv_widget.display_sync_default)."""
        from classplayer.player.mpv_widget import display_sync_default
        return self.q.value("play/display_sync", display_sync_default(), type=bool)

    @display_sync.setter
    def display_sync(self, on: bool) -> None:
        self.q.setValue("play/display_sync", bool(on))

    @property
    def fit_window(self) -> bool:
        """영상을 열 때 창 크기를 영상 비율에 맞춰 검은 띠를 없앤다."""
        return self.q.value("view/fit_window", True, type=bool)

    @fit_window.setter
    def fit_window(self, on: bool) -> None:
        self.q.setValue("view/fit_window", bool(on))

    # --- 일반 ---
    @property
    def volume(self) -> int:
        return int(self.q.value("player/volume", 100))

    @volume.setter
    def volume(self, v: int) -> None:
        self.q.setValue("player/volume", int(v))

    @property
    def recent(self) -> list[str]:
        v = self.q.value("player/recent", [])
        if isinstance(v, str):
            v = [v]
        return [str(x) for x in (v or [])]

    def add_recent(self, item: str, limit: int = 30) -> None:
        items = [item] + [r for r in self.recent if r != item]
        self.q.setValue("player/recent", items[:limit])
