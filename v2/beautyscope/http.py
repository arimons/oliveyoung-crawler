"""수집 엔진: 브라우저 없이 '진짜 크롬처럼 보이는' HTTP 요청.

- curl_cffi 의 impersonate 로 크롬의 접속 지문(TLS/HTTP2)을 흉내 낸다.
- 요청 사이 간격(기본 4초 + 무작위 0-2초), 사이트별 하루 요청 한도.
- 429/503 은 쉬었다가 재시도(최대 3번), 그래도 안 되면 멈춘다.
- 봇 확인 화면이 감지되면 즉시 멈추고, 그 사이트는 일정 시간(기본 12시간) 쉬게 기록한다.
"""
from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass
from typing import Any, Optional

from .blocking import BlockedError, DailyCapReached, RateLimitedError, header_challenge, looks_like_challenge, save_evidence
from .store import Store

log = logging.getLogger("beautyscope.http")


@dataclass
class FetchSettings:
    min_interval: float = 4.0        # 요청 사이 최소 간격(초)
    jitter: float = 2.0              # 간격에 더하는 무작위 시간(초)
    daily_cap: int = 200             # 사이트별 하루 최대 요청 수
    max_retries: int = 3             # 429/503 재시도 횟수
    backoff_base: float = 30.0       # 첫 재시도 대기(초), 이후 2배씩
    cooldown_hours: float = 12.0     # 봇 확인 화면을 만나면 쉬는 시간
    timeout: float = 20.0
    impersonate: Optional[str] = "chrome"   # None 이면 평범한 HTTP 클라이언트처럼 접속
    accept_language: str = "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7"


@dataclass
class Response:
    url: str
    status: int
    text: str
    elapsed: float
    headers: dict
    content: bytes = b""             # 이미지처럼 글자가 아닌 응답 (binary=True 일 때)

    def json(self) -> Any:
        import json
        return json.loads(self.text)


class Fetcher:
    def __init__(self, site: str, store: Store, settings: FetchSettings | None = None, session: Any = None):
        self.site = site
        self.store = store
        self.s = settings or FetchSettings()
        self._last = 0.0
        if session is None:
            from curl_cffi import requests as cr  # 지연 import (테스트에서 가짜 세션 주입 가능)
            session = cr.Session(impersonate=self.s.impersonate) if self.s.impersonate else cr.Session()
        self.session = session
        self.last: Response | None = None   # 마지막 응답 (probe --save-raw 용)

    def _wait_turn(self) -> None:
        gap = self.s.min_interval + random.uniform(0, self.s.jitter)
        remain = self._last + gap - time.monotonic()
        if remain > 0:
            time.sleep(remain)

    def _guard(self) -> None:
        cd = self.store.cooldown(self.site)
        if cd:
            until, reason = cd
            raise BlockedError(
                f"{self.site}: 이전에 차단 신호를 받아 {time.strftime('%m-%d %H:%M', time.localtime(until))}까지 쉬는 중 ({reason}). "
                "기다리거나 'cooldown --clear' 로 해제하세요."
            )
        if self.store.requests_today(self.site) >= self.s.daily_cap:
            raise DailyCapReached(f"{self.site}: 오늘 요청 한도 {self.s.daily_cap}회에 도달했어요.")

    def request(self, method: str, url: str, *, params=None, json_body=None, data=None, headers=None,
                referer: str | None = None, expect_html: bool = True, binary: bool = False) -> Response:
        hdrs = {"Accept-Language": self.s.accept_language}
        if referer:
            hdrs["Referer"] = referer
        if headers:
            hdrs.update(headers)

        delay = self.s.backoff_base
        for attempt in range(self.s.max_retries + 1):
            self._guard()
            self._wait_turn()
            t0 = time.monotonic()
            extra = {"data": data} if data is not None else {}
            r = self.session.request(method, url, params=params, json=json_body, headers=hdrs, **extra,
                                     timeout=self.s.timeout, allow_redirects=True)
            self._last = time.monotonic()
            self.store.count_request(self.site)
            headers_ = dict(r.headers)
            if binary:
                # 이미지 등: 본문은 바이트로 두고, HTML 이 돌아왔을 때(차단 화면 등)만 글자로 본다
                ctype = next((v for k, v in headers_.items() if k.lower() == "content-type"), "")
                content = getattr(r, "content", b"") or b""
                text = (r.text or "") if "html" in ctype.lower() or not content else ""
            else:
                content, text = b"", r.text or ""
            resp = Response(url=str(r.url), status=r.status_code, text=text,
                            elapsed=self._last - t0, headers=headers_, content=content)
            self.last = resp
            log.info("%s %s -> %s (%d bytes, %.1fs)", method, url, resp.status,
                     len(resp.content) if binary else len(resp.text), resp.elapsed)

            if (resp.status in (429, 503) and "challenge" not in resp.text[:5000].lower()
                    and not header_challenge(resp.headers)):
                if attempt < self.s.max_retries:
                    log.warning("HTTP %s, %.0f초 쉬고 다시 시도 (%d/%d)", resp.status, delay, attempt + 1, self.s.max_retries)
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise RateLimitedError(f"{self.site}: HTTP {resp.status} 가 계속돼 멈췄어요.")

            reason = header_challenge(resp.headers)
            if not reason and (expect_html or resp.status >= 400):
                reason = looks_like_challenge(resp.status, resp.text)
            if reason:
                self.store.set_cooldown(self.site, self.s.cooldown_hours, reason)
                saved = save_evidence(resp.text, self.site)
                where = f" 받은 화면은 {saved} 에 저장했어요." if saved else ""
                raise BlockedError(f"{self.site}: 봇 확인/차단 화면 감지 → 풀지 않고 멈춤. {reason}.{where}")
            return resp
        raise RateLimitedError("unreachable")

    def get(self, url: str, **kw) -> Response:
        return self.request("GET", url, **kw)
