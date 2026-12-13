"""사이트 어댑터의 공통 틀. 새 사이트(Amazon, Sephora 등)는 이 세 가지만 채우면 된다."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from ..http import Fetcher
from ..models import Product, Review
from ..store import Store


class SiteAdapter(ABC):
    site: str = ""          # 저장 시 쓰는 사이트 이름
    base_url: str = ""

    def __init__(self, fetcher: Fetcher, store: Store, config: dict | None = None, allow_browser: bool = True):
        self.http = fetcher
        self.store = store
        self.config = config or {}
        self.allow_browser = allow_browser

    @abstractmethod
    def parse_id(self, url_or_id: str) -> str:
        """상품 URL 이나 번호에서 사이트 고유 상품 번호를 뽑는다."""

    @abstractmethod
    def search(self, keyword: str, limit: int = 20) -> list[Product]:
        """키워드 검색 결과 (목록 수준 정보)."""

    @abstractmethod
    def product(self, product_id: str, details: bool = True) -> Product:
        """상품 상세 정보. details=True 면 상세 설명 이미지 목록과 상품정보 고시(전성분)도 채운다."""

    @abstractmethod
    def reviews(self, product_id: str, since: Optional[str] = None, max_reviews: int = 300,
                known_ids: Optional[set] = None) -> list[Review]:
        """리뷰 (최신순, since=YYYY-MM-DD 이후만).

        known_ids 를 주면 이미 저장된 리뷰에 닿는 순간 멈춘다 (최신순이라 그 아래는 이미 모은 것)."""

    def ranking(self, limit: int = 20) -> list[Product]:
        raise NotImplementedError(f"{self.site} 는 랭킹을 지원하지 않아요.")
