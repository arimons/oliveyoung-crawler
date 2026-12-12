"""차단/봇 확인 화면 감지.

원칙: 퍼즐·체크박스 같은 '사람 확인' 화면은 풀지 않는다. 감지되면 멈추고 알린다.
"""
from __future__ import annotations

# 이 표시가 있으면 페이지 크기와 상관없이 봇 확인 화면으로 본다
STRONG_MARKERS = (
    "cf-challenge",
    "challenge-platform",
    "cf_chl_",
    "just a moment...",
    "attention required! | cloudflare",
    "verify you are human",
    "captcha-delivery",       # DataDome
    "px-captcha",             # PerimeterX
    "_incapsula_resource",
)
# 정상 페이지에도 (로그인 위젯 등으로) 들어 있을 수 있어서, 페이지가 작을 때만 차단으로 본다
WEAK_MARKERS = (
    "g-recaptcha",
    "h-captcha",
    "hcaptcha.com",
    "access denied",
    "자동입력 방지",
    "보안문자",
)
SMALL_PAGE = 15000
CHALLENGE_MARKERS = STRONG_MARKERS + WEAK_MARKERS


class BlockedError(RuntimeError):
    """사이트가 봇 확인 화면이나 차단 응답을 보냈을 때. 풀지 않고 멈춘다."""


class RateLimitedError(RuntimeError):
    """429/503 등으로 여러 번 재시도했지만 계속 거절될 때."""


class DailyCapReached(RuntimeError):
    """하루 요청 한도에 도달했을 때."""


def looks_like_challenge(status: int, text: str) -> str | None:
    """봇 확인/차단 화면이면 그 이유를, 아니면 None."""
    text = text or ""
    head = text[:20000].lower()
    for m in STRONG_MARKERS:
        if m in head:
            return f"challenge marker '{m}' (HTTP {status})"
    if len(text) < SMALL_PAGE:
        for m in WEAK_MARKERS:
            if m in head:
                return f"challenge marker '{m}' on small page (HTTP {status})"
    if status in (401, 403):
        return f"HTTP {status} (접근 거부)"
    return None
