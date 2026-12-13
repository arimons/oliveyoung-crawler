"""사이트와 상관없이 같은 모양으로 저장하는 공통 데이터 형식."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Optional


@dataclass
class Product:
    site: str                      # 예: "oliveyoung", "amazon", "sephora"
    product_id: str                # 사이트 안에서의 고유 번호 (올리브영 goodsNo 등)
    url: str
    name: str = ""
    brand: str = ""
    price: Optional[int] = None    # 판매가 (원/센트 등 사이트 통화의 최소 단위가 아닌 표시 단위)
    list_price: Optional[int] = None
    currency: str = ""
    rating: Optional[float] = None
    review_count: Optional[int] = None
    image_url: str = ""
    category: str = ""
    ingredients: str = ""          # 전성분 (상품정보 제공고시의 '모든 성분' 칸 글자 그대로)
    detail_images: list = field(default_factory=list)  # 상세 설명 이미지 주소, 화면 순서대로
    notice: list = field(default_factory=list)  # 상품정보 제공고시 표: [{"title": 표 제목, "items": {항목: 내용}}]
    extra: dict = field(default_factory=dict)   # 사이트별로만 있는 값

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Review:
    site: str
    product_id: str
    review_id: str                 # 사이트가 주는 id, 없으면 내용으로 만든 해시
    text: str
    date: str = ""                 # YYYY-MM-DD
    rating: Optional[float] = None
    author: str = ""
    skin_info: str = ""            # 피부타입/고민 등 (있을 때만)
    option: str = ""               # 구매 옵션
    helpful: Optional[int] = None
    raw: str = ""                  # 원본 JSON 조각 (나중에 필드 추가할 때 재처리용)

    def to_dict(self) -> dict:
        return asdict(self)
