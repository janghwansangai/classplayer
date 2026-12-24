"""재생 품질: 화질 처리 단계(그래픽 카드 몫)와 유튜브 화질(인터넷 몫)을 이 컴퓨터에 맞게 고르는 규칙.

화면 없는 계산만 둔다 (단위 시험 대상). 실제 적용은 MpvWidget, 저장·메뉴는 MainWindow.
"""
from __future__ import annotations

from typing import Any

# 메뉴에서 고르는 값 (설정 play/quality)
QUALITY_MODES = ("auto", "high", "balanced", "fast")
QUALITY_NAMES = {"auto": "자동", "high": "최고 화질", "balanced": "균형", "fast": "부드러움 우선"}
TIERS = ("fast", "balanced", "high")          # 낮은 단계 → 높은 단계

# 단계별 mpv 옵션. 모든 단계가 같은 옵션을 다 적어, 단계를 오가도 앞 단계의 값이 남지 않는다.
TIER_OPTIONS: dict[str, dict[str, Any]] = {
    # 그래픽 카드가 약하거나 없는 컴퓨터: 프레임을 제때 내보내는 것이 먼저
    "fast": {"scale": "bilinear", "cscale": "bilinear", "dscale": "bilinear", "scale-antiring": 0.0,
             "dither": "no", "correct-downscaling": False, "linear-downscaling": False,
             "sigmoid-upscaling": False, "deband": False},
    # mpv 기본값: 또렷한 확대(lanczos)
    "balanced": {"scale": "lanczos", "cscale": "lanczos", "dscale": "hermite", "scale-antiring": 0.0,
                 "dither": "fruit", "correct-downscaling": True, "linear-downscaling": True,
                 "sigmoid-upscaling": True, "deband": False},
    # 가장 또렷한 확대 + 하늘·그림자의 색 띠(압축 자국) 없애기
    "high": {"scale": "ewa_lanczossharp", "cscale": "ewa_lanczossharp", "dscale": "mitchell", "scale-antiring": 0.6,
             "dither": "fruit", "correct-downscaling": True, "linear-downscaling": True,
             "sigmoid-upscaling": True, "deband": True},
}
# 색 띠 없애기 세기 (기본값은 알갱이가 보여서 약하게)
DEBAND = {"deband-iterations": 1, "deband-threshold": 35, "deband-range": 16, "deband-grain": 5}

# 한 프레임 시간 가운데 그리기에 써도 되는 몫 (넘으면 한 단계 낮춤). 그래픽 카드는 한가하면 속도를 스스로 낮춰
# 빠른 카드도 길게 나온다(M4 Pro 1080p '최고 화질' 8ms 인데 프레임은 100% 제때) → 정말 빠듯할 때만 낮춘다
OK_SHARE = 0.60
RAISE_SHARE = 0.30     # 이보다 여유가 많으면 다음 영상부터 한 단계 올려 본다


def starting_tier(renderer: str, software: bool) -> str:
    """아직 재 본 적 없는 그래픽 카드에서 처음 쓸 단계. 잘 모르면 '균형'에서 시작해 재 보고 올린다."""
    r = (renderer or "").lower()
    if software:
        return "fast"
    strong = ("apple m", "geforce rtx", "geforce gtx", "radeon rx", "radeon pro", "intel(r) arc")
    return "high" if any(k in r for k in strong) else "balanced"


def load_class(width: int, height: int, fps: float) -> str:
    """영상의 무게. 4K 60fps 와 1080p 는 같은 그래픽 카드에서도 알맞은 단계가 다르다."""
    return "heavy" if width * height * max(1.0, fps or 30.0) > 3840 * 2160 * 31 else "normal"


def judge_tier(tier: str, cost_ms: float, frame_ms: float, drops: int = 0) -> str:
    """실제로 재 본 결과로 다음에 쓸 단계. cost_ms: 한 프레임 그리는 시간, frame_ms: 프레임 사이 시간."""
    i = TIERS.index(tier)
    share = cost_ms / max(1.0, frame_ms)
    if drops >= 5 or share > OK_SHARE:
        return TIERS[max(0, i - 1)]
    if share < RAISE_SHARE and drops == 0:
        return TIERS[min(len(TIERS) - 1, i + 1)]
    return tier


STRIKES = 3            # 이만큼 잇달아 버거웠을 때만 그 컴퓨터의 단계를 낮춰 기억한다
LIMIT_DAYS = 30        # 낮춰 기억한 뒤 이만큼 지나면 다시 올려 본다 (다른 프로그램·드라이버 탓이었을 수 있다)


def remember_tier(memory: dict[str, str], key: str, used: str, judged: str, day: int) -> str:
    """재 본 결과(used 단계로 틀어 보니 judged 가 알맞음)를 기억하고, 다음 영상에 쓸 단계를 돌려준다.

    한 번 버거웠던 것은 컴퓨터가 잠깐 바빴던 탓일 수 있어 그 영상에서만 낮추고, 다음 영상은 원래 단계로 다시 해 본다.
    (2026-12-24: 한 번에 낮춰 기억했더니 바쁠 때 한 번 튼 뒤로 M4 Pro 가 계속 '부드러움 우선'으로 남았다)
    """
    strikes, limit = f"{key}|{used}|버거움", f"{key}|한도"
    nxt = judged
    if TIERS.index(judged) < TIERS.index(used):
        n = int(memory.get(strikes) or 0) + 1
        if n < STRIKES:
            memory[strikes] = str(n)
            nxt = used
        else:
            memory.pop(strikes, None)
            memory[limit] = f"{judged}@{day}"
    else:
        memory.pop(strikes, None)
        top, _, since = (memory.get(limit) or "").partition("@")
        if top in TIERS and since.isdigit() and day - int(since) < LIMIT_DAYS and TIERS.index(judged) > TIERS.index(top):
            nxt = used
    memory[key] = nxt
    return nxt


# ---------------------------------------------------------------------- 유튜브 화질
HEIGHTS = (480, 720, 1080, 1440, 2160)
# 이 화질을 끊김 없이 이어 받는 데 필요한 인터넷 속도(Mbps): 유튜브의 보통 용량의 약 2배
NEED_MBPS = {2160: 45.0, 1440: 20.0, 1080: 9.0, 720: 4.5, 480: 0.0}
DEFAULT_HEIGHT = 1080          # 아직 속도를 모를 때


def auto_height(rate_mbps: float, screen_px: int) -> int:
    """인터넷 속도와 화면 해상도(세로 픽셀)에 맞는 유튜브 화질. 화면보다 큰 화질은 받지 않는다."""
    top = next((h for h in HEIGHTS if h >= max(720, screen_px) * 0.9), HEIGHTS[-1])
    if rate_mbps <= 0:
        return min(DEFAULT_HEIGHT, top)
    return max((h for h in HEIGHTS if h <= top and NEED_MBPS[h] <= rate_mbps), default=HEIGHTS[0])


def lower_height(h: int) -> int:
    """한 단계 낮은 화질. 더 낮출 것이 없으면 0."""
    return max((x for x in HEIGHTS if x < h), default=0)


def blend_rate(old_mbps: float, new_mbps: float) -> float:
    """잰 인터넷 속도를 기억에 섞는다. 느려진 것은 빨리(수업 중 끊김 방지), 빨라진 것은 천천히 믿는다."""
    if new_mbps <= 0:
        return max(0.0, old_mbps)
    if old_mbps <= 0:
        return new_mbps
    w = 0.7 if new_mbps < old_mbps else 0.4
    return old_mbps * (1 - w) + new_mbps * w
