"""명령줄과 웹 화면이 함께 쓰는 수집 단계.

product → images → reviews 순서의 각 단계를 함수 하나로 둔다. 명령줄(cli.py)과 웹 작업 줄(jobs.py)이
같은 함수를 불러서, 한쪽만 고쳐져 동작이 갈라지는 일을 막는다.
"""
from __future__ import annotations

import json
from dataclasses import fields, replace
from pathlib import Path

from .http import Fetcher, FetchSettings
from .sites import ADAPTERS
from .store import Store


def load_config(path: str | Path) -> dict:
    p = Path(path)
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def fetch_settings(cfg: dict, override: dict | None = None) -> FetchSettings:
    allowed = {f.name for f in fields(FetchSettings)}
    vals = {k: v for k, v in (cfg.get("fetch") or {}).items() if k in allowed}
    vals.update(override or {})
    return FetchSettings(**vals)


def adapter_for(site: str, db: str | Path, cfg: dict, allow_browser: bool = True,
                settings: FetchSettings | None = None, session=None, store: Store | None = None):
    store = store or Store(db)
    cls = ADAPTERS[site]
    fetcher = Fetcher(cls.site, store, settings or fetch_settings(cfg), session=session)
    return cls(fetcher, store, cfg.get(cls.site) or {}, allow_browser=allow_browser)


def product_id_of(site: str, target: str) -> str:
    cls = ADAPTERS[site]
    return cls.parse_id(cls.__new__(cls), target)


def images_root(db: str | Path, out_dir: str | Path | None = None) -> Path:
    return Path(out_dir) if out_dir else Path(db).parent / "images"


def save_product(ad, target: str, details: bool = True):
    """상품을 읽어 저장한다. 오류 화면을 상품으로 잘못 읽은 '껍데기'(가격·평점·리뷰 수·전성분·이미지가 모두 없음)가
    이미 정보가 있는 상품을 덮어쓰려 하면 저장하지 않고 멈춘다(2026-12-14 얼타 오류 화면으로 이름이 덮어써진 일)."""
    if "://" not in target:
        # 상품번호만 오면(DB 화면의 '다시 수집') 저장해 둔 원래 주소로 읽는다. 얼타는 이름 없는 주소에 오류 화면을 준다
        saved = ad.store.get_product(ad.site, ad.parse_id(target))
        if saved and "://" in (saved.get("url") or ""):
            target = saved["url"]
    p = ad.product(target, details=details)
    old = ad.store.get_product(p.site, p.product_id)
    if old and is_shell(p) and not is_shell_dict(old):
        raise RuntimeError("사이트가 상품 정보 대신 빈 화면을 보낸 것 같아요(가격·평점·전성분·이미지가 모두 없음). "
                           "저장된 정보를 지키려고 멈췄어요. 잠시 뒤 다시 수집해 주세요.")
    ad.store.upsert_product(p)
    return p


def is_shell(p) -> bool:
    return is_shell_dict(p.to_dict())


def is_shell_dict(d: dict) -> bool:
    extra = d.get("extra") or {}
    return not any((d.get("price") is not None, d.get("rating") is not None, d.get("review_count"),
                    d.get("ingredients"), d.get("detail_images"), extra.get("gallery_images")))


def collect_images(ad, cfg: dict, db: str | Path, target: str, max_height: int = 65000,
                   do_merge: bool = True, refresh: bool = False, interval: float = 0.5,
                   out_dir: str | Path | None = None, session=None) -> dict | None:
    """상세 이미지 조각과 상품 사진을 받고 이어 붙인다. 이미지 주소를 못 찾으면 None."""
    from . import images
    gid = ad.parse_id(target)
    row = ad.store.get_product(ad.site, gid)

    def has_images(r) -> bool:
        return bool(r and (r.get("detail_images") or (r.get("extra") or {}).get("gallery_images")))

    if refresh or not has_images(row):
        save_product(ad, target if "://" in target else gid)
        row = ad.store.get_product(ad.site, gid)
    if not has_images(row):
        return None
    # 이미지 서버는 요청 수가 많아 간격을 짧게 두고, 하루 한도는 '<사이트>_img' 로 따로 센다
    base = fetch_settings(cfg)
    st = replace(base, min_interval=min(base.min_interval, interval), jitter=min(base.jitter, 0.5),
                 daily_cap=max(base.daily_cap, 3000))
    img_fetcher = Fetcher(ad.site + "_img", ad.store, st, session=session)
    return images.collect(img_fetcher, ad.site, row, images_root(db, out_dir), max_height=max_height,
                          do_merge=do_merge, referer=ad.base_url + "/")


def collect_reviews(ad, target: str, since: str | None = None, max_reviews: int = 250,
                    sort: str = "balanced") -> tuple[int, int, int]:
    """(가져온 수, 새로 저장한 수, 전에 모아 둔 수).

    최신순(latest)이고 since 를 주지 않으면 저장된 리뷰에 닿을 때 멈춘다.
    유용한순·낮은 평점순·균형 수집(balanced)은 날짜순이 아니므로 since 를 자동 추론하지 않고
    중복만 건너뛰며 수집한다.
    """
    gid = ad.parse_id(target)
    supports_sort = bool(getattr(ad, "supports_review_sort", False))
    eff_sort = sort if supports_sort else "latest"
    known = None
    if not since:
        known = ad.store.known_review_ids(ad.site, gid) or None
        if eff_sort == "latest":
            since = ad.store.latest_review_date(ad.site, gid)
    # since 를 직접 주면 예전 리뷰를 더 채우는 용도라 저장된 리뷰에서 멈추지 않는다
    tgt = target if "://" in target else gid
    if supports_sort:
        revs = ad.reviews(tgt, since=since, max_reviews=max_reviews, known_ids=known, sort=eff_sort)
    else:
        revs = ad.reviews(tgt, since=since, max_reviews=max_reviews, known_ids=known)
    added = ad.store.add_reviews(revs)
    return len(revs), added, len(known or ())
