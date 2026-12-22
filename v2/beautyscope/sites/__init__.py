"""사이트 등록부. 새 사이트를 만들면 여기에 한 줄 추가.

URL 분기: 상품 주소를 주면 주소의 사이트 이름(hosts)으로 어떤 어댑터를 쓸지 정한다 (site_for_url).
"""
from __future__ import annotations

from typing import Optional
from urllib.parse import urlparse

from .amazon import Amazon
from .daisomall import DaisoMall
from .oliveyoung import OliveYoung
from .sephora import Sephora
from .ulta import Ulta

ADAPTERS = {
    OliveYoung.site: OliveYoung,
    Sephora.site: Sephora,
    Ulta.site: Ulta,
    Amazon.site: Amazon,
    DaisoMall.site: DaisoMall,
}


def site_for_url(target: str) -> Optional[str]:
    """http 주소면 그 사이트 이름, 아니면 None (상품 번호만 준 경우는 --site 를 따른다)."""
    if not target or "://" not in target:
        return None
    host = (urlparse(target).hostname or "").lower()
    for name, cls in ADAPTERS.items():
        for h in getattr(cls, "hosts", ()) or ():
            if host == h or host.endswith("." + h):
                return name
    return None
