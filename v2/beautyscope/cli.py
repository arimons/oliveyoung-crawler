"""명령줄 사용법:  python -m beautyscope <명령> [옵션]

  probe      서버에서 사이트가 막히는지 몇 번만 조심스럽게 확인 (가장 먼저 실행)
  search     키워드 검색 결과 저장
  ranking    랭킹(베스트) 목록 저장
  product    상품 상세 저장 (상세 설명 이미지 주소, 상품정보 고시·전성분 포함)
  images     상세 설명 이미지 내려받기 + 화면 순서대로 이어 붙이기 (긴 것은 나눔)
  reviews    리뷰 수집 (이미 모은 것 이후만 이어서)
  discover   리뷰 데이터 주소 찾기 (Playwright 필요, 한 번만)
  stats      저장된 리뷰 통계
  export     리뷰 CSV/텍스트 + 상품 정보 JSON + 전성분 CSV 내보내기 (분석 입력용)
  cooldown   차단 쉬는 시간 확인/해제
  cookie-check  아마존 로그인 쿠키 파일 확인 (값은 보여 주지 않음, 리뷰 한 쪽만 받아 로그인 상태 확인)
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

from . import analyze, ops
from .blocking import BlockedError, DailyCapReached, RateLimitedError, SignInRequired, is_queue_page, page_title, thin_page_reason
from .cookies import CookieFileError
from .http import FetchSettings
from .sites import ADAPTERS, site_for_url
from .sites.base import SiteAdapter
from .store import Store

log = logging.getLogger("beautyscope")


load_config = ops.load_config
fetch_settings = ops.fetch_settings


def make_adapter(args, settings: FetchSettings | None = None, session=None):
    cfg = load_config(args.config)
    return ops.adapter_for(args.site, args.db, cfg, allow_browser=not args.no_browser,
                           settings=settings or fetch_settings(cfg), session=session)


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


# ── probe: 서버 차단 확인 ─────────────────────────────────
def cmd_probe(args) -> int:
    """5번 정도만, 5초 이상 간격으로 요청해서 막히는지 본다. 봇 확인 화면이 나오면 즉시 멈춘다."""
    cfg = load_config(args.config)
    if args.product and site_for_url(args.product):     # --product 에 상품 주소를 주면 그 사이트로
        args.site = site_for_url(args.product)
    if args.keyword is None:
        args.keyword = "선크림" if args.site == "oliveyoung" else "iope serum"
    report = {"site": args.site, "started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "modes": {}}
    modes = [("chrome", "chrome")]
    if args.compare:
        modes.append(("plain", None))  # 크롬 흉내 없이 평범한 접속
    verdict_all = "ok"
    for label, imp in modes:
        st = fetch_settings(cfg, {"impersonate": imp, "min_interval": max(5.0, args.interval),
                                  "jitter": 1.0, "max_retries": 0, "cooldown_hours": 1.0})
        ad = make_adapter(args, st)
        ad.store.clear_cooldown(ad.site)
        steps, verdict = [], "ok"
        base = ad.base_url

        def save_raw(name):
            if not args.save_raw or ad.http.last is None:
                return None
            raw_dir = Path(args.raw_dir)
            raw_dir.mkdir(parents=True, exist_ok=True)
            path = raw_dir / f"{label}_{name}.html"
            path.write_text(ad.http.last.text, encoding="utf-8")
            return str(path)

        def response_info():
            r = ad.http.last
            if r is None:
                return {}
            info = {"status": r.status, "bytes": len(r.text), "title": page_title(r.text)}
            if r.url:
                info["url"] = r.url
            return info

        def step(name, fn):
            nonlocal verdict
            t0 = time.monotonic()
            row = {"step": name}
            ad.http.last = None
            try:
                row.update(fn() or {})
                row["result"] = row.pop("_result", "ok")
                if row["result"] == "suspect" and verdict == "ok":
                    verdict = "suspect"
            except BlockedError as e:
                row["result"], verdict = "blocked", "blocked"
                row["detail"] = str(e)
            except RateLimitedError as e:
                row["result"], verdict = "rate_limited", "rate_limited"
                row["detail"] = str(e)
            except Exception as e:  # 네트워크 오류 등
                row["result"] = "error"
                row["detail"] = f"{type(e).__name__}: {e}"[:300]
                if verdict == "ok":
                    verdict = "error"
            raw = save_raw(name)
            if raw:
                row["raw_file"] = raw
            row["seconds"] = round(time.monotonic() - t0, 1)
            steps.append(row)
            print(f"  [{label}] {name:<10} {row['result']:<12} {row.get('summary', row.get('detail', ''))}",
                  flush=True)
            return row["result"] in ("ok", "suspect", "setup")

        def page(url, referer=None):
            r = ad.http.get(url, referer=referer)
            row = {"status": r.status, "bytes": len(r.text), "title": page_title(r.text),
                   "summary": f"HTTP {r.status}, {len(r.text):,} bytes, 제목 '{page_title(r.text)[:40]}'"}
            if is_queue_page(r.text):
                # 접속 대기열 안내 페이지: 차단이 아니다. 건너뛰지 않고, 데이터는 다음 단계(랭킹 등)에서 확인
                row["note"] = "접속 대기열(NetFunnel) 중간 페이지. 차단 아님, 이 페이지엔 데이터 없음"
                row["summary"] += f" → {row['note']}"
                return row
            odd = thin_page_reason(r.status, r.text)
            if odd:
                row["_result"], row["suspect_reason"] = "suspect", odd
                row["summary"] += f" → 확인 필요: {odd}"
            return row

        def list_step(fetch_items, what):
            items = fetch_items()
            found["items"] = found.get("items") or items
            row = {**response_info(), "products_parsed": len(items),
                   "summary": f"{len(items)}개 상품 읽음" + (f" (첫 상품: {items[0].brand} {items[0].name[:30]})" if items else ""),
                   "first": items[0].to_dict() if items else None}
            if not items and getattr(ad, "notice", None):
                # 고장이 아니라 '설정 한 번 필요' (예: 검색 목록 주소를 아직 모름)
                row["_result"], row["note"] = "setup", ad.notice
                row["summary"] += f" → 설정 필요: {ad.notice}"
                return row
            if not items:
                row["_result"] = "suspect"
                odd = thin_page_reason(row.get("status", 0), ad.http.last.text if ad.http.last else "")
                row["suspect_reason"] = (f"{what} 페이지는 받았지만 상품을 못 읽음"
                                         + (f" ({odd})" if odd else f" ({row.get('bytes', 0):,} bytes, 제목 '{row.get('title', '')[:40]}')"))
                row["summary"] += f" → 확인 필요: {row['suspect_reason']}"
            return row

        found = {}

        def do_search():
            ad.allow_browser = False   # probe 는 브라우저 없이 요청 몇 번만
            return list_step(lambda: ad.search(args.keyword, limit=5), "검색")

        def do_product():
            gid = args.product or (found.get("items") or [None])[0]
            if gid is None:
                return {"summary": "읽은 상품이 없어 건너뜀 (--product 로 상품번호를 직접 줄 수 있어요)"}
            gid = gid if isinstance(gid, str) else gid.product_id
            ad.allow_browser = False
            p = ad.product(gid, details=False)   # probe 는 요청 몇 번만: 상세 이미지·고시는 따로 확인
            row = {**response_info(), "product": p.to_dict(),
                   "summary": f"{p.name[:30] or '(이름 못 읽음)'} / 가격 {p.price} / 평점 {p.rating} / 리뷰 {p.review_count}"}
            if not p.name or p.price is None:
                row["_result"] = "suspect"
                row["suspect_reason"] = "상세 페이지에서 이름이나 가격을 못 읽음"
            return row

        print(f"\n== {label} 방식으로 확인 ==")
        ok = step("main", lambda: page(base + getattr(ad, "home_path", "/")))
        if ok and type(ad).ranking is not SiteAdapter.ranking:   # 랭킹이 있는 사이트만 (지금은 올리브영)
            ok = step("ranking", lambda: list_step(lambda: ad.ranking(limit=5), "랭킹"))
        if ok:
            ok = step("search", do_search)
        if ok:
            step("product", do_product)
        report["modes"][label] = {"verdict": verdict, "steps": steps}
        if label != "chrome":
            # 비교용 평범한 접속은 막히는 게 보통이라 최종 결과에 넣지 않고 따로 보여 준다
            report["compare_plain"] = verdict
            # 비교용 접속이 받은 차단 신호로 실제 수집(크롬 흉내)까지 쉬지 않도록, 여기서 걸린 쉬는 시간은 지운다
            ad.store.clear_cooldown(ad.site)
            print(f"  (비교) 크롬 흉내 없는 평범한 접속: {verdict}. 실제 수집은 크롬 흉내 방식만 써서 최종 결과와는 별개예요.")
            continue
        if verdict != "ok" and verdict_all in ("ok", "suspect"):
            verdict_all = verdict
        if verdict == "blocked":
            print("  봇 확인/차단 화면이 나와서 여기서 멈춥니다 (풀지 않음).")
            break

    if args.browser and verdict_all != "blocked" and args.site == "oliveyoung":
        print("\n== 화면 없는 브라우저로 상세 페이지 한 번 확인 ==")
        try:
            from .browser import BrowserSession
            gid = args.product or "A000000184228"
            with BrowserSession() as b:
                b.goto(f"https://www.oliveyoung.co.kr/store/goods/getGoodsDetail.do?goodsNo={gid}", wait=4)
                html = b.rendered_html()
            report["browser"] = {"result": "ok", "bytes": len(html), "json_responses": len(b.captured)}
            print(f"  ok, {len(html):,} bytes, 페이지가 받아온 JSON {len(b.captured)}개")
        except BlockedError as e:
            report["browser"] = {"result": "blocked", "detail": str(e)}
            print("  blocked:", e)
        except Exception as e:
            report["browser"] = {"result": "error", "detail": f"{type(e).__name__}: {e}"[:300]}
            print("  error:", report["browser"]["detail"])

    report["verdict"] = verdict_all
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    msg = {"ok": "막히지 않았어요. 수집을 시작해도 됩니다.",
           "suspect": "차단 화면은 아니지만 일부 응답이 정상 페이지로 보이지 않아요. 보고서의 suspect_reason 을 확인하고, "
                      "--save-raw 로 받은 HTML 을 확인해 주세요.",
           "blocked": "봇 확인/차단 화면이 나왔어요. 이 서버에서는 지금 방식으로 수집하지 마세요.",
           "rate_limited": "요청이 너무 많다는 응답(429/503)이 왔어요. 간격을 늘려 나중에 다시 확인하세요.",
           "error": "접속 자체가 안 됐어요. 서버의 외부 접속(프록시/방화벽) 설정을 먼저 확인하세요."}[verdict_all]
    print(f"\n결과: {verdict_all}  {msg}\n보고서: {out}")
    return {"ok": 0, "suspect": 1}.get(verdict_all, 2)


# ── 수집 명령 ───────────────────────────────────────────
EMPTY_LIST_HINT = ("상품을 하나도 못 읽었어요. 페이지 구조가 바뀌었을 수 있어요. "
                   "`probe --save-raw` 로 받은 HTML 을 data/probe_raw/ 에 저장해 확인해 주세요.")
def cmd_search(args) -> int:
    ad = make_adapter(args)
    items = ad.search(args.keyword, limit=args.limit)
    for p in items:
        ad.store.upsert_product(p)
    _print([p.to_dict() for p in items])
    print(f"{len(items)}개 저장", file=sys.stderr)
    if not items:
        print(EMPTY_LIST_HINT, file=sys.stderr)
    return 0


def cmd_ranking(args) -> int:
    ad = make_adapter(args)
    items = ad.ranking(limit=args.limit)
    for p in items:
        ad.store.upsert_product(p)
    _print([p.to_dict() for p in items])
    if not items:
        print(EMPTY_LIST_HINT, file=sys.stderr)
    return 0


def cmd_product(args) -> int:
    ad = make_adapter(args)
    p = ops.save_product(ad, args.target, details=not args.basic)
    _print(p.to_dict())
    if not args.basic:
        n_ing = len(analyze.split_ingredients(p.ingredients))
        print(f"상세 설명 이미지 {len(p.detail_images)}장 ({p.extra.get('description_type') or '종류 모름'}), "
              f"상품정보 고시 표 {len(p.notice)}개, 전성분 {n_ing}개", file=sys.stderr)
        if p.extra.get("ingredients_source"):
            print(f"전성분 찾은 곳: {p.extra['ingredients_source']}", file=sys.stderr)
        elif p.extra.get("ingredients_missing"):
            hint = len(p.extra.get("ingredient_image_hints") or [])
            print("이 상품 페이지 글에는 전성분이 없어요" + (f" (설명 이름에 ingredient 가 든 그림 {hint}장)" if hint else "")
                  + (f". 'Active Ingredients' 칸: {p.extra['active_ingredients']}" if p.extra.get("active_ingredients") else ""),
                  file=sys.stderr)
        gallery = p.extra.get("gallery_images") or []
        if gallery:
            print(f"상품 사진 {len(gallery)}장", file=sys.stderr)
        if p.extra.get("videos"):
            print(f"상품 영상 주소 {len(p.extra['videos'])}개 (extra.videos, 파일은 안 받음)", file=sys.stderr)
        if p.detail_images or gallery:
            print(f"이미지 받기: python -m beautyscope --site {p.site} images {p.product_id}", file=sys.stderr)
    return 0


def cmd_images(args) -> int:
    cfg = load_config(args.config)
    ad = make_adapter(args)
    m = ops.collect_images(ad, cfg, args.db, args.target, max_height=args.max_height, do_merge=not args.no_merge,
                           refresh=args.refresh, interval=args.interval, out_dir=args.out_dir)
    if m is None:
        print("이미지 주소를 못 찾았어요. data/debug/ 에 저장된 응답을 보내 주세요.", file=sys.stderr)
        return 1
    ok = sum(1 for r in m["pieces"] if r["file"])
    g_ok = sum(1 for r in m["gallery"] if r["file"])
    print(f"상세 조각 {ok}/{len(m['pieces'])}장, 이어 붙인 파일 {len(m['merged'])}개, "
          f"상품 사진 {g_ok}/{len(m['gallery'])}장 → {m['folder']}", file=sys.stderr)
    for name in m["merged"]:
        print(str(Path(m["folder"]) / name))
    return 0 if ok == len(m["pieces"]) and g_ok == len(m["gallery"]) else 1


def cmd_reviews(args) -> int:
    ad = make_adapter(args)
    got, added, known = ops.collect_reviews(ad, args.target, since=args.since, max_reviews=args.max, sort=args.sort)
    if known and not args.since:
        print(f"이미 모아 둔 리뷰 {known}개가 있어서, 그보다 새 리뷰만 가져왔습니다.", file=sys.stderr)
    stop = getattr(ad, "last_review_stop", "")
    print(f"가져온 리뷰 {got}개, 새로 저장 {added}개" + (f" · 멈춘 이유: {stop}" if stop else ""), file=sys.stderr)
    return 0


def cmd_discover(args) -> int:
    ad = make_adapter(args)
    if not hasattr(ad, "discover"):
        print("이 사이트는 discover 를 지원하지 않아요.", file=sys.stderr)
        return 1
    out_dir = str(Path(args.db).parent)
    if args.search:
        rep = ad.discover_search(args.search, out_dir=out_dir)
        print(f"화면에 보인 상품 {rep['products_on_screen']}개")
        print("검색 목록처럼 보이는 응답:", rep.get("best_search_candidate"))
        print("보고서:", rep["report_path"])
        if not args.target:
            return 0
    if not args.target:
        print("상품번호나 --search 키워드를 주세요.", file=sys.stderr)
        return 1
    rep = ad.discover(args.target, out_dir=out_dir)
    print("리뷰처럼 보이는 응답:", rep.get("best_review_candidate"))
    print("보고서:", rep["report_path"])
    return 0


def cmd_stats(args) -> int:
    store = Store(args.db)
    ad_cls = ADAPTERS[args.site]
    gid = ad_cls.parse_id(ad_cls.__new__(ad_cls), args.target)
    _print(analyze.stats(store, args.site, gid))
    return 0


def cmd_export(args) -> int:
    store = Store(args.db)
    ad_cls = ADAPTERS[args.site]
    gid = ad_cls.parse_id(ad_cls.__new__(ad_cls), args.target)
    for f in analyze.export(store, args.site, gid, args.out_dir):
        print(f)
    return 0


def cmd_cooldown(args) -> int:
    store = Store(args.db)
    if args.clear:
        store.clear_cooldown(args.site)
        print(f"{args.site} 쉬는 시간 해제")
        return 0
    cd = store.cooldown(args.site)
    print(f"{args.site}: " + (f"{time.strftime('%m-%d %H:%M', time.localtime(cd[0]))}까지 쉬는 중 ({cd[1]})"
                              if cd else "쉬는 중 아님") + f", 오늘 요청 {store.requests_today(args.site)}회")
    return 0


def cmd_serve(args) -> int:
    try:
        import uvicorn
        from .web import create_app
    except ImportError as e:
        print(f"웹 화면에 필요한 패키지가 없어요({e.name}). pip install -r requirements-web.txt 를 먼저 해 주세요.")
        return 2
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(f"주의: {args.host} 로 열면 다른 컴퓨터에서도 로그인 없이 들어올 수 있어요. 보통은 127.0.0.1 로 두고 일정관리 화면을 거쳐 쓰세요.")
    uvicorn.run(create_app(args.db, args.config), host=args.host, port=args.port, log_level="info")
    return 0


def cmd_cookie_check(args) -> int:
    """아마존 쿠키 파일을 확인한다. 쿠키 값은 어디에도 쓰지 않고, 이름이 있는지와 개수만 알린다.
    상품을 주면 그 상품의 리뷰 목록 첫 쪽(요청 1번)을 받아 로그인 상태로 보이는지까지 본다."""
    import os
    import stat
    args.site = "amazon"
    ad = make_adapter(args)
    path = ad.cookie_file()
    report = {"cookie_file": path or None}
    if not path:
        report["ok"] = False
        report["message"] = (f"쿠키 파일을 정하지 않았어요. --amazon-cookies 경로, 환경변수 {ad.COOKIE_ENV}, "
                             f"beautyscope.json 의 amazon.cookies_file, 또는 기본 위치 {ad.DEFAULT_COOKIE_FILE} 중 하나에 두세요.")
        _print(report)
        return 1
    cookies = ad._load_cookies()
    mode = stat.S_IMODE(os.stat(path).st_mode)
    report.update(permissions=oct(mode), private=not (mode & 0o077), amazon_cookies=len(cookies),
                  login_cookies=[k for k in ad.LOGIN_COOKIES if k in cookies])
    ok = bool(report["login_cookies"])
    if args.target:
        asin = ad.parse_id(args.target)
        r = ad._get(ad.review_page_url(asin, "recent", "all_stars", 1))
        try:
            ad.check_sign_in(r.url, r.text)
            from .sites.amazon import review_total
            n = len(ad.parse_reviews(asin, r.text))
            report.update(asin=asin, signed_in=True, reviews_on_first_page=n, reviews_total=review_total(r.text))
            ok = ok and n > 0
        except SignInRequired as e:
            report.update(asin=asin, signed_in=False, message=str(e))
            ok = False
    report["ok"] = ok
    _print(report)
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="beautyscope", description="화장품 상품/리뷰 수집기")
    ap.add_argument("--db", default="data/beautyscope.db", help="SQLite 파일 위치")
    ap.add_argument("--config", default="beautyscope.json", help="설정 파일 (없어도 됨)")
    ap.add_argument("--site", default="oliveyoung", choices=sorted(ADAPTERS))
    ap.add_argument("--no-browser", action="store_true", help="브라우저(Playwright) 대체 수집을 쓰지 않음")
    ap.add_argument("--show-browser", action="store_true", help="브라우저 창을 띄워서 보여 줌 (화면 있는 컴퓨터에서 확인용)")
    ap.add_argument("--amazon-cookies", metavar="PATH",
                    help="아마존 로그인 쿠키 파일(cookies.txt). 환경변수 BEAUTYSCOPE_AMAZON_COOKIES 와 같음")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe", help="서버에서 차단 여부 확인")
    p.add_argument("--keyword", default=None, help="검색해 볼 단어 (기본: 올리브영 '선크림', 그 밖 'iope serum')")
    p.add_argument("--product", help="확인할 상품번호나 상품 주소 (없으면 검색 첫 상품). 주소를 주면 그 사이트로 확인")
    p.add_argument("--interval", type=float, default=5.0, help="요청 간격(초), 최소 5")
    p.add_argument("--compare", action="store_true", help="크롬 흉내 없는 평범한 접속도 비교")
    p.add_argument("--browser", action="store_true", help="화면 없는 브라우저로도 한 번 확인 (Playwright 필요)")
    p.add_argument("--out", default="data/probe_report.json")
    p.add_argument("--save-raw", action="store_true", help="각 단계에서 받은 HTML 을 파일로 저장 (원인 확인용)")
    p.add_argument("--raw-dir", default="data/probe_raw", help="--save-raw 저장 위치")
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("search"); p.add_argument("keyword"); p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_search)
    p = sub.add_parser("ranking"); p.add_argument("--limit", type=int, default=20); p.set_defaults(func=cmd_ranking)
    p = sub.add_parser("product"); p.add_argument("target", help="상품 URL 또는 상품번호")
    p.add_argument("--basic", action="store_true", help="상세 설명 이미지·상품정보 고시는 받지 않음 (요청 1번)")
    p.set_defaults(func=cmd_product)
    p = sub.add_parser("images", help="상세 설명 이미지 받기 + 이어 붙이기")
    p.add_argument("target", help="상품 URL 또는 상품번호")
    p.add_argument("--max-height", type=int, default=65000, help="이어 붙인 파일 한 장의 최대 높이(px). AI 로 읽힐 땐 4000 정도가 글자가 잘 보임")
    p.add_argument("--no-merge", action="store_true", help="조각만 받고 이어 붙이지 않음")
    p.add_argument("--refresh", action="store_true", help="저장된 이미지 주소 대신 사이트에서 다시 읽음")
    p.add_argument("--interval", type=float, default=0.5, help="이미지 요청 간격(초)")
    p.add_argument("--out-dir", help="저장 위치 (기본: DB 옆 images/)")
    p.set_defaults(func=cmd_images)
    p = sub.add_parser("reviews"); p.add_argument("target")
    p.add_argument("--since", help="YYYY-MM-DD 이후 리뷰만"); p.add_argument("--max", type=int, default=300)
    p.add_argument("--sort", default="balanced", choices=("balanced", "useful", "low_rating", "latest", "stars"),
                   help="리뷰 고르는 방식 (기본 balanced: 유용 40%%·낮은평점 40%%·최신 20%%). stars 는 아마존 별점별 전부")
    p.set_defaults(func=cmd_reviews)
    p = sub.add_parser("cookie-check", help="아마존 로그인 쿠키 파일 확인 (값은 안 보여 줌)")
    p.add_argument("target", nargs="?", help="리뷰 첫 쪽으로 로그인 상태를 확인할 아마존 상품 주소나 ASIN")
    p.set_defaults(func=cmd_cookie_check)
    p = sub.add_parser("discover"); p.add_argument("target", nargs="?", help="리뷰 주소를 찾을 상품번호")
    p.add_argument("--search", metavar="KEYWORD", help="검색 목록을 불러오는 주소 찾기 (예: --search 선크림)")
    p.set_defaults(func=cmd_discover)
    p = sub.add_parser("stats"); p.add_argument("target"); p.set_defaults(func=cmd_stats)
    p = sub.add_parser("export"); p.add_argument("target"); p.add_argument("--out-dir", default="exports")
    p.set_defaults(func=cmd_export)
    p = sub.add_parser("cooldown"); p.add_argument("--clear", action="store_true"); p.set_defaults(func=cmd_cooldown)
    p = sub.add_parser("serve", help="웹 화면 띄우기 (수집 · DB · AI 분석 보고서)")
    p.add_argument("--host", default="127.0.0.1", help="기본은 이 컴퓨터 안에서만 열림")
    p.add_argument("--port", type=int, default=8030)
    p.set_defaults(func=cmd_serve)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # URL 분기: 상품 주소를 주면 주소의 사이트로 어댑터를 고른다 (--site 를 따로 안 줘도 됨)
    detected = site_for_url(getattr(args, "target", None) or "")
    if detected and detected != args.site:
        if args.site != "oliveyoung":
            print(f"주소가 {detected} 라서 --site {args.site} 대신 {detected} 로 처리해요.", file=sys.stderr)
        args.site = detected
    import os
    os.environ.setdefault("BEAUTYSCOPE_DATA", str(Path(args.db).parent))
    if args.amazon_cookies:
        os.environ["BEAUTYSCOPE_AMAZON_COOKIES"] = os.path.expanduser(args.amazon_cookies)
    if args.show_browser:
        import os
        os.environ["BEAUTYSCOPE_SHOW_BROWSER"] = "1"
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    try:
        return args.func(args)
    except BlockedError as e:
        print(f"\n멈춤: {e}", file=sys.stderr)
        return 3
    except DailyCapReached as e:
        print(f"\n멈춤: {e}", file=sys.stderr)
        return 4
    except RateLimitedError as e:
        print(f"\n멈춤: {e}", file=sys.stderr)
        return 5
    except SignInRequired as e:
        print(f"\n멈춤(로그인 필요): {e}", file=sys.stderr)
        return 6
    except CookieFileError as e:
        print(f"\n멈춤: {e}", file=sys.stderr)
        return 7
