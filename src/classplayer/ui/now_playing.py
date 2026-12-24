"""재생 출처 색(재생목록 앰버, 내 영상 파랑)과 목록 글 줄바꿈. 줄 그리기는 ui/side.py 의 RowDelegate."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontMetricsF, QTextLayout, QTextOption

PLAYLIST_COLOR = "#f59e0b"
LIBRARY_COLOR = "#60a5fa"


def wrap_text(text: str, font, fm: QFontMetricsF, width: float, max_lines: int) -> list[str]:
    """글을 폭에 맞춰 줄바꿈하고 max_lines 줄을 넘으면 마지막 줄을 … 로 줄인다."""
    layout = QTextLayout(text, font)
    to = QTextOption()
    to.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(to)
    layout.beginLayout()
    lines: list[tuple[int, int]] = []
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(width)
        lines.append((line.textStart(), line.textLength()))
    layout.endLayout()
    out = [text[a:a + n].rstrip() for a, n in lines]
    if len(out) > max_lines:
        rest = text[lines[max_lines - 1][0]:].strip()
        out = out[:max_lines - 1] + [fm.elidedText(rest, Qt.TextElideMode.ElideRight, width)]
    return out or [""]
