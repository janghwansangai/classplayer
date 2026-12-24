"""시안 C 아이콘: 선 굵기 1.9의 단순한 SVG 아이콘을 원하는 색으로 그려 QIcon 으로 만든다."""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

# viewBox 0 0 24 24, stroke="currentColor" 자리에 색을 넣는다
_PATHS: dict[str, str] = {
    "play": '<path d="M7 4.5l12.5 7.5L7 19.5z" fill="C" stroke="none"/>',
    "pause": '<path d="M7 5h3.2v14H7zM13.8 5H17v14h-3.2z" fill="C" stroke="none"/>',
    "back10": '<path d="M3 12a9 9 0 1 0 3-6.7M3 4v5h5"/><text x="12" y="15.6" font-size="7.5" font-weight="700" '
              'text-anchor="middle" fill="C" stroke="none" font-family="Helvetica">10</text>',
    "fwd10": '<path d="M21 12a9 9 0 1 1-3-6.7M21 4v5h-5"/><text x="12" y="15.6" font-size="7.5" font-weight="700" '
             'text-anchor="middle" fill="C" stroke="none" font-family="Helvetica">10</text>',
    "volume": '<path d="M4 10v4h4l5 4V6l-5 4z" fill="C" stroke-linejoin="round"/><path d="M16 9a4 4 0 0 1 0 6M18.5 6.5a8 8 0 0 1 0 11"/>',
    "mute": '<path d="M4 10v4h4l5 4V6l-5 4z" fill="C" stroke-linejoin="round"/><path d="M16.5 9.5l5 5M21.5 9.5l-5 5"/>',
    "subs": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 12h4M7 15h7M13 12h4"/>',
    "camera": '<path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/>',
    "globe": '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18"/>',
    "reset": '<path d="M3 12a9 9 0 1 0 3-6.7M3 4v5h5"/>',
    "full": '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
    "exitfull": '<path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5"/>',
    "record": '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="4.2" fill="#ef4444" stroke="none"/>',
    "audio": '<path d="M4 14v-4a8 8 0 0 1 16 0v4"/><rect x="3" y="14" width="4" height="6" rx="1"/><rect x="17" y="14" width="4" height="6" rx="1"/>',
    "link": '<path d="M10 13a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1 1"/><path d="M14 11a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1-1"/>',
    "download": '<path d="M12 3v12m0 0l-4-4m4 4l4-4M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>',
    "folder": '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    "more": '<circle cx="5" cy="12" r="1.7" fill="C" stroke="none"/><circle cx="12" cy="12" r="1.7" fill="C" stroke="none"/>'
            '<circle cx="19" cy="12" r="1.7" fill="C" stroke="none"/>',
    # 옆 막대: 라이브러리(영상 묶음), 자동 받기(내려받기 + 되풀이)
    "library": '<rect x="3" y="7" width="15" height="13" rx="2"/><path d="M6 4h13a2 2 0 0 1 2 2v11"/>'
               '<path d="M9 11v5l4-2.5z" fill="C" stroke="none"/>',
    "autodl": '<path d="M12 3v9m0 0l-3.5-3.5M12 12l3.5-3.5M4 15v3a2 2 0 0 0 2 2h7"/>'
              '<path d="M21 15.5a3.5 3.5 0 1 1-1-2.45M21 11.5v2.3h-2.3"/>',
    "search": '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "minus": '<path d="M5 12h14"/>',
    "refresh": '<path d="M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7"/>',
    "music": '<path d="M9 18V5l11-2v13"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="17.5" cy="16" r="2.5"/>',
    "repeat": '<path d="M17 2l3 3-3 3"/><path d="M4 11V9a4 4 0 0 1 4-4h12"/><path d="M7 22l-3-3 3-3"/>'
              '<path d="M20 13v2a4 4 0 0 1-4 4H4"/>',
    "repeat1": '<path d="M17 2l3 3-3 3"/><path d="M4 11V9a4 4 0 0 1 4-4h12"/><path d="M7 22l-3-3 3-3"/>'
               '<path d="M20 13v2a4 4 0 0 1-4 4H4"/><text x="12" y="14.6" font-size="7.5" font-weight="800" '
               'text-anchor="middle" fill="C" stroke="none" font-family="Helvetica">1</text>',
    "window": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18"/><path d="M6.5 6.5h.01M9 6.5h.01"/>',
    "grid": '<rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/>'
            '<rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/>',
    # 이전·다음: 막대 + 삼각형 (글자 기호 ⏮⏭ 는 윈도우에서 컬러 이모지로 바뀌어 그림으로 그린다)
    "prev": '<path d="M6.5 5v14"/><path d="M18 5.8L9.6 12l8.4 6.2z" fill="C"/>',
    "next": '<path d="M17.5 5v14"/><path d="M6 5.8L14.4 12 6 18.2z" fill="C"/>',
    "list": '<path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1.2" fill="C"/>'
            '<circle cx="4.5" cy="12" r="1.2" fill="C"/><circle cx="4.5" cy="18" r="1.2" fill="C"/>',
    "scissors": '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M8.1 7.9L20 20M8.1 16.1L20 4"/>',
    # 통영상 탐색기: 폴더 + 썸네일 칸, 화살표, 드라이브(구름), 영상(필름)
    "explorer": '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>'
                '<rect x="7" y="11" width="4" height="3.2" rx=".6" fill="C" stroke="none"/>'
                '<rect x="13" y="11" width="4" height="3.2" rx=".6" fill="C" stroke="none"/>'
                '<rect x="7" y="15.4" width="4" height="2.2" rx=".6" fill="C" stroke="none"/>'
                '<rect x="13" y="15.4" width="4" height="2.2" rx=".6" fill="C" stroke="none"/>',
    # 옆 창 (시안 A): 담김 표시, 섞기, 거르기, 닫기, 꺾쇠, 하트
    "check": '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    "shuffle": '<path d="M3 6h3c5 0 7 12 12 12h3M3 18h3c1.8 0 3.2-1.5 4.4-3.5M13.6 9.5C14.8 7.500 16.2 6 18 6h3"/>'
               '<path d="M18.5 3.5L21 6l-2.5 2.5M18.5 15.5L21 18l-2.5 2.5"/>',
    "filter": '<path d="M4 6h16M7 12h10M10 18h4"/>',
    "close": '<path d="M6 6l12 12M18 6L6 18"/>',
    "chevright": '<path d="M9 5l7 7-7 7"/>',
    "chevdown": '<path d="M5 9l7 7 7-7"/>',
    "heart": '<path d="M12 20s-7.500-4.700-7.500-10.200A4.300 4.300 0 0 1 12 7.200a4.300 4.300 0 0 1 7.500 2.600C19.500 15.300 12 20 12 20z"/>',
    "down": '<path d="M12 5v14M6 13l6 6 6-6"/>',
    "left": '<path d="M19 12H5M11 6l-6 6 6 6"/>',
    "right": '<path d="M5 12h14M13 6l6 6-6 6"/>',
    "up": '<path d="M12 19V5M6 11l6-6 6 6"/>',
    "cloud": '<path d="M7 18a4.5 4.5 0 0 1-.6-8.96A6 6 0 0 1 18 9.5a4.25 4.25 0 0 1-.5 8.5z"/>',
    "film": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 5v14M17 5v14M3 9.5h4M3 14.5h4M17 9.5h4M17 14.5h4"/>',
    "drive": '<rect x="3" y="13" width="18" height="7" rx="2"/><path d="M5 13l2.5-7h9L19 13"/><path d="M16.5 16.5h.01"/>',
    "home": '<path d="M4 11l8-7 8 7v8a1 1 0 0 1-1 1h-4v-6H9v6H5a1 1 0 0 1-1-1z"/>',
}


def svg(name: str, color: str = "#d9dbe3") -> bytes:
    body = _PATHS[name].replace('"C"', f'"{color}"')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" '
            f'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">{body}</svg>').encode()


@lru_cache(maxsize=256)
def pixmap(name: str, color: str = "#d9dbe3", size: int = 20, dpr: float = 2.0) -> QPixmap:
    px = int(size * dpr)
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    r = QSvgRenderer(QByteArray(svg(name, color)))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    r.render(p, QRectF(0, 0, px, px))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def icon(name: str, color: str = "#d9dbe3", active: str | None = None, size: int = 20) -> QIcon:
    """기본 색, 눌린(checked) 상태 색을 함께 담은 아이콘."""
    ic = QIcon()
    ic.addPixmap(pixmap(name, color, size), QIcon.Mode.Normal, QIcon.State.Off)
    ic.addPixmap(pixmap(name, active or color, size), QIcon.Mode.Normal, QIcon.State.On)
    ic.addPixmap(pixmap(name, "#5b5e69", size), QIcon.Mode.Disabled, QIcon.State.Off)
    return ic
