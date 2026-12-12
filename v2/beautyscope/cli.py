"""명령줄 사용법:  python -m beautyscope <명령> [옵션]

  probe      서버에서 사이트가 막히는지 몇 번만 조심스럽게 확인 (가장 먼저 실행)
  search     키워드 검색 결과 저장
  ranking    랭킹(베스트) 목록 저장
  product    상품 상세 저장
  reviews    리뷰 수집 (이미 모은 것 이후만 이어서)
  discover   리뷰 데이터 주소 찾기 (Playwright 필요, 한 번만)
  stats      저장된 리뷰 통계
  export     리뷰를 CSV/텍스트로 내보내기 (AI 분석 입력용)
  cooldown   차단 쉬는 시간 확인/해제
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from dataclasses import fields
from pathlib import Path

from . import analyze
from .blocking import BlockedError, DailyCapReached, RateLimitedError
from .http import Fetcher, FetchSettings
from .sites import ADAPTERS
from .store import Store

log = logging.getLogger("beautyscope")


def load_config(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def fetch_settings(cfg: dict, override: dict | None = None) -> FetchSettings:
    allowed = {f.name for f in fields(FetchSettings)}
    vals = {k: v for k, v in (cfg.get("fetch") or {}).items() if k in allowed}
    vals.update(override or {})
    return FetchSettings(**vals)


def make_adapter(args, settings: FetchSettings | None = None, session=None):
    cfg = load_config(args.config)
    store = Store(args.db)
    cls = ADAPTERS[args.site]
    fetcher = Fetcher(cls.site, store, settings or fetch_settings(cfg), session=session)
    return cls(fetcher, store, cfg.get(cls.site) or {}, allow_browser=not args.no_browser)


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


# ── probe: 서버 차단 확인 ─────────────────────────────────
def cmd_probe(args) -> int:
    """5번 정도만, 5초 이상 간격으로 요청해서 막히는지 본다. 봇 확인 화면이 나오면 즉시 멈춘다."""
    cfg = load_config(args.config)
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

        def step(name, fn):
            nonlocal verdict
            t0 = time.monotonic()
            row = {"step": name}
            try:
                row.update(fn() or {})
                row["result"] = "ok"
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
            row["seconds"] = round(time.monotonic() - t0, 1)
            steps.append(row)
            print(f"  [{label}] {name:<10} {row['result']:<12} {row.get('summary', row.get('detail', ''))}",
                  flush=True)
            return row["result"] == "ok"

        def page(url, referer=None):
            r = ad.http.get(url, referer=referer)
            return {"status": r.status, "bytes": len(r.text), "summary": f"HTTP {r.status}, {len(r.text):,} bytes"}

        found = {}

        def do_search():
            items = ad.search(args.keyword, limit=5)
            found["items"] = items
            return {"products_parsed": len(items),
                    "summary": f"{len(items)}개 상품 읽음" + (f" (첫 상품: {items[0].name[:30]})" if items else ""),
                    "first": items[0].to_dict() if items else None}

        def do_product():
            gid = args.product or (found.get("items") or [None])[0]
            if gid is None:
                return {"summary": "검색 결과가 없어 건너뜀"}
            gid = gid if isinstance(gid, str) else gid.product_id
            ad.allow_browser = False
            p = ad.product(gid)
            return {"product": p.to_dict(),
                    "summary": f"{p.name[:30] or '(이름 못 읽음)'} / 가격 {p.price} / 평점 {p.rating} / 리뷰 {p.review_count}"}

        print(f"\n== {label} 방식으로 확인 ==")
        ok = step("main", lambda: page(base + "/store/main/main.do"))
        if ok:
            ok = step("ranking", lambda: page(base + "/store/main/getBestList.do", base + "/store/main/main.do"))
        if ok:
            ok = step("search", do_search)
        if ok:
            step("product", do_product)
        report["modes"][label] = {"verdict": verdict, "steps": steps}
        if verdict != "ok":
            verdict_all = verdict
        if verdict == "blocked":
            print("  봇 확인/차단 화면이 나와서 여기서 멈춥니다 (풀지 않음).")
            break

    if args.browser and verdict_all != "blocked":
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
           "blocked": "봇 확인/차단 화면이 나왔어요. 이 서버에서는 지금 방식으로 수집하지 마세요.",
           "rate_limited": "요청이 너무 많다는 응답(429/503)이 왔어요. 간격을 늘려 나중에 다시 확인하세요.",
           "error": "접속 자체가 안 됐어요. 서버의 외부 접속(프록시/방화벽) 설정을 먼저 확인하세요."}[verdict_all]
    print(f"\n결과: {verdict_all}  {msg}\n보고서: {out}")
    return 0 if verdict_all == "ok" else 2


# ── 수집 명령 ───────────────────────────────────────────
def cmd_search(args) -> int:
    ad = make_adapter(args)
    items = ad.search(args.keyword, limit=args.limit)
    for p in items:
        ad.store.upsert_product(p)
    _print([p.to_dict() for p in items])
    print(f"{len(items)}개 저장", file=sys.stderr)
    return 0


def cmd_ranking(args) -> int:
    ad = make_adapter(args)
    items = ad.ranking(limit=args.limit)
    for p in items:
        ad.store.upsert_product(p)
    _print([p.to_dict() for p in items])
    return 0


def cmd_product(args) -> int:
    ad = make_adapter(args)
    p = ad.product(args.target)
    ad.store.upsert_product(p)
    _print(p.to_dict())
    return 0


def cmd_reviews(args) -> int:
    ad = make_adapter(args)
    gid = ad.parse_id(args.target)
    since = args.since or ad.store.latest_review_date(ad.site, gid)
    if since and not args.since:
        print(f"이미 {since} 까지 모아 둔 리뷰가 있어서 그 이후만 가져옵니다.", file=sys.stderr)
    revs = ad.reviews(gid, since=since, max_reviews=args.max)
    added = ad.store.add_reviews(revs)
    print(f"가져온 리뷰 {len(revs)}개, 새로 저장 {added}개", file=sys.stderr)
    return 0


def cmd_discover(args) -> int:
    ad = make_adapter(args)
    if not hasattr(ad, "discover"):
        print("이 사이트는 discover 를 지원하지 않아요.", file=sys.stderr)
        return 1
    rep = ad.discover(args.target, out_dir=str(Path(args.db).parent))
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


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="beautyscope", description="화장품 상품/리뷰 수집기")
    ap.add_argument("--db", default="data/beautyscope.db", help="SQLite 파일 위치")
    ap.add_argument("--config", default="beautyscope.json", help="설정 파일 (없어도 됨)")
    ap.add_argument("--site", default="oliveyoung", choices=sorted(ADAPTERS))
    ap.add_argument("--no-browser", action="store_true", help="브라우저(Playwright) 대체 수집을 쓰지 않음")
    ap.add_argument("--show-browser", action="store_true", help="브라우저 창을 띄워서 보여 줌 (화면 있는 컴퓨터에서 확인용)")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe", help="서버에서 차단 여부 확인")
    p.add_argument("--keyword", default="선크림")
    p.add_argument("--product", help="확인할 상품번호 (없으면 검색 첫 상품)")
    p.add_argument("--interval", type=float, default=5.0, help="요청 간격(초), 최소 5")
    p.add_argument("--compare", action="store_true", help="크롬 흉내 없는 평범한 접속도 비교")
    p.add_argument("--browser", action="store_true", help="화면 없는 브라우저로도 한 번 확인 (Playwright 필요)")
    p.add_argument("--out", default="data/probe_report.json")
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("search"); p.add_argument("keyword"); p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_search)
    p = sub.add_parser("ranking"); p.add_argument("--limit", type=int, default=20); p.set_defaults(func=cmd_ranking)
    p = sub.add_parser("product"); p.add_argument("target", help="상품 URL 또는 상품번호"); p.set_defaults(func=cmd_product)
    p = sub.add_parser("reviews"); p.add_argument("target")
    p.add_argument("--since", help="YYYY-MM-DD 이후 리뷰만"); p.add_argument("--max", type=int, default=300)
    p.set_defaults(func=cmd_reviews)
    p = sub.add_parser("discover"); p.add_argument("target"); p.set_defaults(func=cmd_discover)
    p = sub.add_parser("stats"); p.add_argument("target"); p.set_defaults(func=cmd_stats)
    p = sub.add_parser("export"); p.add_argument("target"); p.add_argument("--out-dir", default="exports")
    p.set_defaults(func=cmd_export)
    p = sub.add_parser("cooldown"); p.add_argument("--clear", action="store_true"); p.set_defaults(func=cmd_cooldown)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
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
