"""로그인 쿠키 파일 읽기 (아마존 리뷰용).

브라우저 확장 "Get cookies.txt LOCALLY" 가 내보내는 파일을 읽는다.
- Netscape 형식(cookies.txt): 줄마다 탭으로 나뉜 7칸 (도메인, 하위도메인, 경로, https 전용, 만료, 이름, 값).
  HttpOnly 쿠키는 줄 앞에 '#HttpOnly_' 가 붙어 있어 주석처럼 보이지만 쿠키다.
- JSON 형식: [{"domain": …, "name": …, "value": …, "expirationDate": …}, …]

원칙
- 쿠키 값은 계정 열쇠다. 로그·화면·오류 메시지에 값을 절대 쓰지 않는다(이름과 개수만).
- 정해 준 도메인(예: amazon.com)과 그 하위 도메인 쿠키만 남긴다. 다른 사이트 쿠키는 버린다.
- 파일을 고치지 않는다. 사이트가 새로 준 쿠키는 이번 실행 동안 메모리에서만 쓴다.
"""
from __future__ import annotations

import json
import logging
import os
import stat
import time
from pathlib import Path

log = logging.getLogger("beautyscope.cookies")


class CookieFileError(RuntimeError):
    """쿠키 파일이 없거나 읽을 수 없을 때."""


def domain_matches(domain: str, allowed: str) -> bool:
    d = (domain or "").strip().lstrip(".").lower()
    a = allowed.strip().lstrip(".").lower()
    return d == a or d.endswith("." + a)


def load_cookie_file(path: str | Path, allowed_domain: str, now: float | None = None) -> dict[str, str]:
    """파일에서 allowed_domain 쿠키만 {이름: 값} 으로. 만료된 쿠키는 뺀다.

    같은 이름이 여러 도메인에 있으면 더 구체적인 도메인(www.amazon.com 보다 .amazon.com 이 덜 구체적)을 쓴다.
    """
    p = Path(os.path.expanduser(str(path)))
    if not p.is_file():
        raise CookieFileError(f"쿠키 파일이 없어요: {p}")
    try:
        text = p.read_text(encoding="utf-8-sig")
    except OSError as e:
        raise CookieFileError(f"쿠키 파일을 읽을 수 없어요: {p} ({e.__class__.__name__})") from None
    warn_if_open(p)
    now = time.time() if now is None else now
    rows = _parse_json(text) if text.lstrip().startswith(("[", "{")) else _parse_netscape(text)
    picked: dict[str, tuple[int, str]] = {}
    for domain, name, value, expires in rows:
        if not name or not domain_matches(domain, allowed_domain):
            continue
        if expires and expires > 0 and expires < now:
            continue
        rank = len(domain.lstrip("."))
        if name not in picked or rank >= picked[name][0]:
            picked[name] = (rank, value)
    return {k: v for k, (_, v) in picked.items()}


def warn_if_open(p: Path) -> None:
    """다른 사용자도 읽을 수 있게 열려 있으면 알려 준다 (chmod 600 권장)."""
    try:
        mode = p.stat().st_mode
    except OSError:
        return
    if os.name == "posix" and mode & (stat.S_IRWXG | stat.S_IRWXO):
        log.warning("쿠키 파일 %s 을 다른 사용자도 읽을 수 있어요. 'chmod 600 %s' 로 나만 읽게 바꿔 주세요.", p, p)


def _parse_netscape(text: str) -> list[tuple[str, str, str, int]]:
    out = []
    for line in text.splitlines():
        line = line.rstrip("\r\n")
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, _sub, _path, _secure, expires, name = parts[:6]
        value = "\t".join(parts[6:])
        try:
            exp = int(float(expires or 0))
        except ValueError:
            exp = 0
        out.append((domain, name, value, exp))
    return out


def _parse_json(text: str) -> list[tuple[str, str, str, int]]:
    try:
        data = json.loads(text)
    except ValueError:
        raise CookieFileError("쿠키 파일이 Netscape(cookies.txt)도 JSON 도 아니에요.") from None
    if isinstance(data, dict):
        data = data.get("cookies") or []
    out = []
    for c in data if isinstance(data, list) else []:
        if not isinstance(c, dict):
            continue
        exp = c.get("expirationDate") or c.get("expires") or 0
        try:
            exp = int(float(exp))
        except (TypeError, ValueError):
            exp = 0
        out.append((str(c.get("domain") or ""), str(c.get("name") or ""), str(c.get("value") or ""), exp))
    return out
