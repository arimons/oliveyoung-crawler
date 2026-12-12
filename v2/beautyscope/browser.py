"""선택 기능: Playwright(화면 없는 크롬)로 페이지를 열고, 페이지가 몰래 받아오는 JSON 응답을 엿듣는다.

쓰임새 두 가지
1. discover: 리뷰/상품 데이터가 어떤 주소(API)에서 오는지 찾아 보고서로 남긴다.
   한 번 찾으면 설정 파일에 적어 두고, 그다음부터는 브라우저 없이 HTTP 로만 수집한다.
2. 대체 수집: API 주소를 아직 모를 때, 브라우저로 리뷰 탭을 열고 스크롤하면서 오는 JSON 을 모은다.

봇 확인 화면이 나오면 풀지 않고 멈춘다.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .blocking import BlockedError, looks_like_challenge, save_evidence

log = logging.getLogger("beautyscope.browser")


@dataclass
class CapturedJSON:
    url: str
    method: str
    status: int
    post_data: Optional[str]
    payload: Any


@dataclass
class BrowserSession:
    # 화면을 보며 확인하고 싶으면 --show-browser (맥/윈도우처럼 화면 있는 컴퓨터에서만)
    headless: bool = field(default_factory=lambda: os.environ.get("BEAUTYSCOPE_SHOW_BROWSER") != "1")
    locale: str = "ko-KR"
    captured: list[CapturedJSON] = field(default_factory=list)
    # True 면 JSON 이 아닌 HTML 조각 응답(예전 방식 목록 페이지가 jQuery 로 받아오는 것)도 글자로 모은다
    capture_text: bool = False

    def __enter__(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:
            raise RuntimeError(
                "Playwright 가 설치돼 있지 않아요. pip install playwright 후 "
                "python -m playwright install --with-deps chromium 을 실행하세요."
            ) from e
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=self.headless)
        self._ctx = self._browser.new_context(locale=self.locale, viewport={"width": 1440, "height": 900})
        self.page = self._ctx.new_page()
        self.page.on("response", self._on_response)
        return self

    def __exit__(self, *exc):
        for closer in (getattr(self, "_ctx", None), getattr(self, "_browser", None)):
            try:
                closer and closer.close()
            except Exception:
                pass
        if getattr(self, "_pw", None):
            self._pw.stop()

    def _on_response(self, resp) -> None:
        try:
            ctype = resp.headers.get("content-type", "")
            req = resp.request
            if req.resource_type not in ("xhr", "fetch"):
                return
            if "json" in ctype:
                payload = resp.json()
            elif self.capture_text and ("html" in ctype or "text/plain" in ctype):
                payload = resp.text()[:800000]
            else:
                return
            self.captured.append(CapturedJSON(resp.url, req.method, resp.status, req.post_data, payload))
        except Exception:
            pass

    def goto(self, url: str, wait: float = 3.0) -> None:
        self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
        time.sleep(wait)
        self.check_blocked()

    def check_blocked(self) -> None:
        html = self.page.content()
        reason = looks_like_challenge(200, html)
        if reason:
            saved = save_evidence(html, "browser")
            where = f" 감지한 화면을 {saved} 에 저장했어요." if saved else ""
            raise BlockedError(f"브라우저에서도 봇 확인/차단 화면 감지 → 풀지 않고 멈춤. {reason}.{where}")

    def click_text(self, text: str, role: str = "button") -> bool:
        """화면의 버튼을 글자로 찾아 누른다 (Shadow DOM 안쪽도 찾음)."""
        try:
            loc = self.page.get_by_role(role, name=text).first
            loc.click(timeout=5000)
            time.sleep(1.5)
            return True
        except Exception:
            return False

    def scroll_until(self, stop: Callable[[], bool], max_scrolls: int = 60, pause: float = 1.5) -> int:
        last_h, n = 0, 0
        for n in range(1, max_scrolls + 1):
            self.page.mouse.wheel(0, 4000)
            time.sleep(pause)
            self.check_blocked()
            if stop():
                break
            h = self.page.evaluate("document.body.scrollHeight")
            if h == last_h:
                time.sleep(pause)
                if self.page.evaluate("document.body.scrollHeight") == h:
                    break
            last_h = h
        return n

    def rendered_html(self) -> str:
        return self.page.content()
