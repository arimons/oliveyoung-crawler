"""차단/봇 확인 화면 감지.

원칙: 퍼즐·체크박스 같은 '사람 확인' 화면은 풀지 않는다. 감지되면 멈추고 알린다.
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path

# 이 표시가 있으면 페이지 크기와 상관없이 봇 확인 화면으로 본다
# 주의: "challenge-platform" 이라는 글자만으로는 판단하지 않는다. Cloudflare 는 정상 페이지에도
# /cdn-cgi/challenge-platform/scripts/jsd/main.js 같은 감시용 스크립트를 끼워 넣는다(브라우저 화면에서
# 특히 그렇다). 2026-12-13 맥의 브라우저에서 이것 때문에 정상 검색 페이지를 차단으로 잘못 본 적이 있다.
# 진짜 확인 화면에는 window._cf_chl_opt 와 /orchestrate/ 스크립트가 있다.
STRONG_MARKERS = (
    "cf-challenge",
    "cf_chl_",
    "just a moment...",
    "attention required! | cloudflare",
    "verify you are human",
    "captcha-delivery",       # DataDome
    "px-captcha",             # PerimeterX
    "_incapsula_resource",
    "window._cf_chl_opt",     # Cloudflare JS 확인 화면 (2026-12 클라우드 서버에서 실제로 받은 화면)
    "challenge-platform/h/g/orchestrate",
    "/orchestrate/chl_page",
    "/orchestrate/managed",
    "/errors/validatecaptcha",          # 아마존 'Robot Check' 화면
    "enter the characters you see below",
    "type the characters you see in this image",
)
# 제목(<title>)에 이 글자가 있으면 기다림/확인 화면으로 본다
TITLE_MARKERS = (
    "잠시만 기다려",            # 올리브영 Cloudflare 확인 화면 제목: "잠시만 기다려 주세요 - 올리브영"
    "just a moment",
    "attention required",
    "access denied",
    "robot check",              # 아마존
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


class SignInRequired(RuntimeError):
    """로그인이 필요한 화면(아마존 로그인 페이지 등)이 나왔을 때. 쿠키 파일을 새로 받아야 한다.
    차단이 아니라서 쉬는 시간(쿨다운)은 걸지 않는다."""


def page_title(text: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", text or "", re.I | re.S)
    return re.sub(r"\s+", " ", m.group(1)).strip()[:120] if m else ""


def header_challenge(headers: dict | None) -> str | None:
    """Cloudflare 는 확인 화면을 보낼 때 응답 머리말에 cf-mitigated: challenge 를 붙인다."""
    for k, v in (headers or {}).items():
        if str(k).lower() == "cf-mitigated" and "challenge" in str(v).lower():
            return "응답 머리말 cf-mitigated: challenge (Cloudflare 확인 화면)"
    return None


def looks_like_challenge(status: int, text: str, headers: dict | None = None) -> str | None:
    """봇 확인/차단 화면이면 그 이유를, 아니면 None."""
    reason = header_challenge(headers)
    if reason:
        return f"{reason} (HTTP {status})"
    text = text or ""
    title = page_title(text).lower()
    for m in TITLE_MARKERS:
        if m in title:
            return f"page title '{page_title(text)}' (HTTP {status})"
    # 큰 페이지 끝부분에 확인 스크립트가 붙는 경우도 있어 앞뒤를 같이 본다
    head = (text[:20000] + text[-20000:]).lower()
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


THIN_PAGE = 10000


def is_queue_page(text: str) -> bool:
    """올리브영 메인 같은 곳이 먼저 보내는 '접속 대기열(NetFunnel)' 중간 페이지인지.

    차단이 아니라 사람이 몰릴 때 순서를 정하는 안내 페이지다. 브라우저에서는 스크립트가 돌아
    진짜 페이지로 넘어간다. 이 프로그램은 대기열을 건너뛰려 하지 않고, 이런 페이지는 건너뛰고
    데이터가 바로 오는 다른 페이지(랭킹, 상세)를 쓴다.
    """
    low = (text or "").lower()
    return len(text or "") < THIN_PAGE and "netfunnel" in low


def thin_page_reason(status: int, text: str) -> str | None:
    """차단 화면은 아니지만 '정상 페이지라고 보기엔 이상한' 응답이면 그 이유를 알려 준다.

    멈추거나 쉬는 시간을 걸지는 않는다. probe 에서 'ok' 대신 'suspect' 로 표시하는 데 쓴다.
    """
    text = text or ""
    low = text.lower()
    if is_queue_page(text):
        return f"접속 대기열(NetFunnel) 중간 페이지 ({len(text):,} bytes, 데이터 없음)"
    if re.search(r"<meta[^>]+http-equiv=[\"']?refresh", low) or re.search(r"location\.(replace|href)\s*[=(]", low[:5000]):
        return f"다른 주소로 넘기는 작은 페이지 ({len(text):,} bytes)"
    if status == 202 and len(text) < THIN_PAGE:
        return (f"HTTP 202 작은 페이지 ({len(text):,} bytes). 아마존 같은 곳이 첫 화면에 보내는 보안 확인용 중간 페이지일 수 있어요. "
                "풀지 않고, 검색·상품 단계가 열리는지로 판단해요")
    if len(text) < THIN_PAGE:
        return f"페이지가 너무 작음 ({len(text):,} bytes, 정상 화면은 보통 수십-수백 KB)"
    return None


def save_evidence(text: str, label: str) -> str | None:
    """차단으로 판정한 그 응답을 그대로 파일로 남긴다 (요청을 더 보내지 않고, 나중에 진짜 확인 화면이었는지 보기 위해).

    저장 위치: BEAUTYSCOPE_DATA 환경 변수(기본 data) 아래 blocked_pages/.
    """
    try:
        d = Path(os.environ.get("BEAUTYSCOPE_DATA", "data")) / "blocked_pages"
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{time.strftime('%Y%m%d_%H%M%S')}_{re.sub(r'[^A-Za-z0-9_-]+', '_', label)[:40]}.html"
        path.write_text(text or "", encoding="utf-8")
        return str(path)
    except Exception:
        return None
