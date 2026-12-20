"""상품 수집기 웹 화면 (수집 · DB · AI 분석 보고서).

  python -m beautyscope serve --host 127.0.0.1 --port 8030

- Schedule Manager 가 로그인 뒤 /tools/collector/ 로 이 화면을 넘겨 준다(SM app/routes/collector.py).
  그래서 이 서버는 바깥에 직접 열지 않고 127.0.0.1 에만 띄운다. 이 화면에는 따로 로그인이 없다.
- SM 이 붙여 보내는 X-Forwarded-Prefix 를 보고 모든 주소 앞에 그 경로를 붙인다. 직접 열면 접두사 없이 돈다.
- 수집·검색·분석은 누르면 작업 줄(jobs.py)에 쌓이고 뒤에서 차례로 돈다. 화면은 몇 초마다 작업 목록만 다시 읽는다.
"""
from __future__ import annotations

import io
import logging
import json
import os
import re
import tempfile
import time
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import ai, analyze, ops, report, slides
from ..jobs import JobQueue, Runner, Worker
from ..sites import ADAPTERS, site_for_url
from ..store import Store

HERE = Path(__file__).parent
SITE_NAMES = report.SITE_NAMES
log = logging.getLogger("beautyscope.web")
_PREFIX_OK = re.compile(r"^(/[A-Za-z0-9._-]+)+$")
_SITE_OK = re.compile(r"^[a-z]+$")


REVIEW_SORTS = ("balanced", "useful", "low_rating", "latest", "stars")


def _clean_sort(value: str) -> str:
    return value if value in REVIEW_SORTS else "balanced"


def _prefix(request: Request) -> str:
    p = (request.headers.get("x-forwarded-prefix") or os.environ.get("BEAUTYSCOPE_BASE_PATH") or "").rstrip("/")
    return p if p and _PREFIX_OK.match(p) else ""


def _check_site(site: str) -> str:
    if site not in ADAPTERS:
        raise HTTPException(404, "모르는 사이트예요.")
    return site


def _check_pid(pid: str) -> str:
    if not pid or len(pid) > 80 or "/" in pid or "\\" in pid or pid in (".", ".."):
        raise HTTPException(404)
    return pid


def create_app(db: str = "data/beautyscope.db", config: str = "beautyscope.json", start_workers: bool = True,
               runner: Runner | None = None) -> FastAPI:
    queue = JobQueue(db)
    runner = runner or Runner(queue, db, config, allow_browser=bool(ops.load_config(config).get("web", {}).get("allow_browser")))
    workers: list[Worker] = []

    @asynccontextmanager
    async def lifespan(_app):
        if start_workers:
            queue.reset_interrupted()
            for lane in ("net", "ai"):
                w = Worker(runner, lane)
                w.start()
                workers.append(w)
        yield
        for w in workers:
            w.stop()

    app = FastAPI(title="상품 수집기", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.queue, app.state.runner, app.state.db, app.state.config = queue, runner, db, config
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(site_names=SITE_NAMES, sites=list(ADAPTERS), md=report.md_to_html, price=report._price)

    def store() -> Store:
        return Store(db)

    def render(request: Request, name: str, nav: str, **ctx) -> HTMLResponse:
        base = _prefix(request)
        ctx.setdefault("is_admin", is_admin(request))
        ctx.setdefault("is_lab5", is_lab5(request))
        ctx.update(request=request, nav=nav, base=base, embedded=bool(request.headers.get("x-forwarded-prefix")),
                   u=lambda path="": base + path, static_v=_static_version())
        return templates.TemplateResponse(request, name, ctx)

    def go(request: Request, path: str) -> RedirectResponse:
        return RedirectResponse(_prefix(request) + path, status_code=303)

    def who(request: Request) -> str:
        """요청한 사람. SM 이 로그인 사용자를 X-SM-User(퍼센트 인코딩)로 넘긴다. 수집기는 루프백에서만 받으므로 믿는다."""
        from urllib.parse import unquote
        return unquote(request.headers.get("x-sm-user") or "")[:80]

    def who_profile(request: Request) -> tuple[str, str]:
        """(이름, 소속). X-SM-Name·X-SM-Team 을 쓰고, 헤더가 없으면 X-SM-User('이름 (소속)')에서 뽑는다."""
        from urllib.parse import unquote
        if "x-sm-name" in request.headers or "x-sm-team" in request.headers:
            return (unquote(request.headers.get("x-sm-name") or "").strip()[:40],
                    unquote(request.headers.get("x-sm-team") or "").strip()[:50])
        raw = who(request).strip()
        m = re.match(r"^(.*?)\s*\(([^()]+)\)\s*$", raw)
        if m:
            return m.group(1).strip()[:40], m.group(2).strip()[:50]
        return raw[:40], ""

    def is_lab5(request: Request) -> bool:
        """로그인 사용자가 스킨케어5 Lab 소속인지."""
        _, team = who_profile(request)
        lab5_conf = ((ops.load_config(config) or {}).get("slides") or {}).get("lab5") or {}
        return slides.is_lab5_team(team, lab5_conf.get("teams"))

    def is_admin(request: Request) -> bool:
        """SM 관리자(소유자 경로 또는 관리자 역할)만 요청자를 본다. SM 이 X-SM-Admin: 1 로 알려 준다."""
        return request.headers.get("x-sm-admin") == "1"

    def site_status() -> list[dict]:
        s = store()
        cap = ops.fetch_settings(ops.load_config(config)).daily_cap
        rows = []
        for site in ADAPTERS:
            cd = s.cooldown(site)
            today = s.requests_today(site)
            rows.append({"site": site, "name": SITE_NAMES.get(site, site), "today": today, "cap": cap,
                         "pct": min(100, round(100 * today / cap)) if cap else 0,
                         "images_today": s.requests_today(site + "_img"),
                         "cooldown_until": time.strftime("%m-%d %H:%M", time.localtime(cd[0])) if cd else "",
                         "cooldown_reason": cd[1] if cd else ""})
        return rows

    def decorate(jobs: list[dict]) -> list[dict]:
        """작업 목록에 긴 주소 대신 보여 줄 상품 이름·번호를 붙인다."""
        s = store()
        for j in jobs:
            j["label"], j["pid"] = j.get("target") or "", ""
            if j["kind"] == "search":
                j["label"] = "랭킹" if (j.get("params") or {}).get("ranking") else f"'{j['target']}' 검색"
                continue
            try:
                pid = j["target"] if j["kind"] == "analyze" else ops.product_id_of(j["site"], j["target"])
            except Exception:  # noqa: BLE001 - 번호를 못 뽑으면 입력 그대로 보인다
                pid = ""
            if pid:
                j["pid"] = pid
                p = s.get_product(j["site"], pid)
                j["label"] = (p or {}).get("name") or pid
        return jobs

    # ── 공통 ─────────────────────────────────────────
    @app.get("/")
    def home(request: Request):
        return go(request, "/collect")

    @app.get("/jobs", response_class=HTMLResponse)
    def jobs_fragment(request: Request, lane: str = "net"):
        kinds = ("analyze",) if lane == "ai" else ("collect", "search")
        return render(request, "_jobs.html", "", jobs=decorate(queue.recent(40, kinds)), lane=lane)

    @app.post("/jobs/{job_id}/cancel")
    def cancel_job(request: Request, job_id: int, back: str = Form("/collect")):
        queue.cancel(job_id)
        return go(request, back if back.startswith("/") and not back.startswith("//") else "/collect")

    @app.get("/api/jobs")
    def api_jobs(request: Request, limit: int = 30):
        jobs = queue.recent(min(limit, 200))
        if not is_admin(request):
            jobs = [{k: v for k, v in j.items() if k != "created_by"} for j in jobs]
        return JSONResponse({"active": queue.active_count(), "jobs": jobs})

    @app.get("/api/status")
    def api_status():
        conf = ai.ai_config(ops.load_config(config))
        return JSONResponse({"sites": site_status(), "active": queue.active_count(),
                             "ai": {"ready": conf.ready, "model": conf.model}})

    # ── 수집 ─────────────────────────────────────────
    @app.get("/collect", response_class=HTMLResponse)
    def collect_page(request: Request):
        return render(request, "collect.html", "collect", jobs=decorate(queue.recent(40, ("collect", "search"))),
                      site_rows=site_status(), recent=store().list_products(limit=8))

    @app.post("/collect")
    def collect_submit(request: Request, targets: str = Form(""), site: str = Form("oliveyoung"),
                       images: str = Form(""), reviews: str = Form(""), review_max: int = Form(250),
                       review_sort: str = Form("balanced"), since: str = Form("")):
        _check_site(site)
        params = {"images": bool(images), "reviews": bool(reviews), "review_max": max(1, min(review_max, 5000)),
                  "review_sort": _clean_sort(review_sort),
                  "since": since if re.match(r"^\d{4}-\d{2}-\d{2}$", since or "") else ""}
        seen = set()
        for line in targets.splitlines():
            t = line.strip()
            if not t or t.startswith("#"):
                continue
            s = site_for_url(t) or site
            if "://" in t and not site_for_url(t):
                continue          # 모르는 사이트 주소는 건너뛴다
            key = (s, t)
            if key in seen:
                continue
            seen.add(key)
            queue.add("collect", s, t[:500], params, who(request))
        return go(request, "/collect")

    @app.post("/search")
    def search_submit(request: Request, site: str = Form("oliveyoung"), keyword: str = Form(""),
                      limit: int = Form(20), ranking: str = Form("")):
        _check_site(site)
        if not keyword.strip() and not ranking:
            return go(request, "/collect")
        queue.add("search", site, keyword.strip()[:100] if not ranking else "랭킹",
                  {"limit": max(1, min(limit, 100)), "ranking": bool(ranking)}, who(request))
        return go(request, "/collect")

    @app.get("/search/{job_id}", response_class=HTMLResponse)
    def search_results(request: Request, job_id: int):
        job = queue.get(job_id)
        if not job or job["kind"] != "search":
            raise HTTPException(404, "검색 작업이 없어요.")
        rows = job.get("result") if isinstance(job.get("result"), list) else []
        s = store()
        for r in rows:
            r["in_db"] = bool(s.get_product(job["site"], r.get("product_id", "")))
        label = "랭킹" if (job.get("params") or {}).get("ranking") else f"'{job['target']}' 검색"
        return render(request, "search_results.html", "collect", job=job, rows=rows, label=label, site_names=SITE_NAMES)

    @app.post("/search/{job_id}/collect")
    def search_collect(request: Request, job_id: int, pick: list[str] = Form([]), images: str = Form(""),
                       reviews: str = Form("")):
        job = queue.get(job_id)
        if not job or job["kind"] != "search":
            raise HTTPException(404, "검색 작업이 없어요.")
        allowed = {r.get("url") or r.get("product_id") for r in (job.get("result") or []) if isinstance(r, dict)}
        params = {"images": bool(images), "reviews": bool(reviews), "review_max": 250, "review_sort": "balanced", "since": ""}
        for t in dict.fromkeys(pick):
            if t in allowed:                       # 그 검색 결과에 있던 상품만
                queue.add("collect", job["site"], t[:500], params, who(request))
        return go(request, "/collect")

    @app.post("/cooldown/{site}/clear")
    def cooldown_clear(request: Request, site: str):
        _check_site(site)
        store().clear_cooldown(site)
        return go(request, "/collect")

    # ── DB (상품 목록 + 상세) ────────────────────────
    def last_collect(site: str, pid: str) -> dict:
        """이 상품을 마지막으로 수집 요청한 사람과 때(관리자 화면용). 없으면 빈 dict."""
        for j in queue.recent(300, ("collect",)):
            if j.get("site") != site or not j.get("created_by"):
                continue
            target = j.get("target") or ""
            try:
                found = target == pid or ops.product_id_of(site, target) == pid
            except Exception:  # noqa: BLE001 - 번호를 못 뽑는 옛 입력은 건너뛴다
                found = False
            if found:
                return {"by": j["created_by"], "at": j.get("finished_at") or j.get("created_at") or ""}
        return {}

    def product_context(site: str, pid: str, tab: str, page: int = 1) -> dict:
        s = store()
        p = s.get_product(site, pid)
        if not p:
            raise HTTPException(404, "저장된 상품이 없어요.")
        folder = ops.images_root(db) / site / pid
        manifest = {}
        if (folder / "images.json").exists():
            try:
                manifest = json.loads((folder / "images.json").read_text(encoding="utf-8"))
            except ValueError:
                manifest = {}
        merged = manifest.get("merged") or []
        pieces = [r["file"] for r in manifest.get("pieces") or [] if r.get("file")]
        gallery = [r["file"] for r in manifest.get("gallery") or [] if r.get("file")]
        stats = analyze.stats(s, site, pid)
        dist = stats.get("rating_dist") or {}
        top = max(dist.values()) if dist else 0
        per = 30
        all_reviews = s.reviews(site, pid) if tab == "reviews" else []
        return {
            "p": p, "site": site, "pid": pid, "tab": tab, "stats": stats, "dist_max": top,
            "merged": merged, "pieces": pieces, "gallery": gallery,
            "videos": (p.get("extra") or {}).get("videos") or [],
            "ingredients": analyze.split_ingredients(p.get("ingredients") or ""),
            "notice": p.get("notice") or [],
            "has_image_analysis": bool(queue.latest_analysis(site, pid, "image")),
            "requested": last_collect(site, pid),
            "reviews": all_reviews[(page - 1) * per: page * per], "page": page,
            "pages": max(1, -(-len(all_reviews) // per)),
            "img_analysis": queue.latest_analysis(site, pid, "image"),
            "rev_analysis": queue.latest_analysis(site, pid, "review"),
            "thumb": (f"/files/{site}/{pid}/{gallery[0]}" if gallery else "") ,
        }

    @app.get("/products", response_class=HTMLResponse)
    def products_page(request: Request, q: str = "", fsite: str = "", ing: str = ""):
        items = store().list_products(q=q.strip(), site=fsite if fsite in ADAPTERS else "", ingredient=ing.strip())
        return render(request, "products.html", "products", items=items, q=q, fsite=fsite, ing=ing, sel=None)

    @app.get("/products/{site}/{pid}", response_class=HTMLResponse)
    def product_page(request: Request, site: str, pid: str, tab: str = "images", page: int = 1,
                     q: str = "", fsite: str = "", ing: str = ""):
        _check_site(site); _check_pid(pid)
        tab = "images" if tab == "gallery" else tab          # 예전 '사진 · 영상' 탭 주소는 합친 이미지 탭으로
        tab = tab if tab in ("images", "ingredients", "notice", "reviews", "ai") else "images"
        items = store().list_products(q=q.strip(), site=fsite if fsite in ADAPTERS else "", ingredient=ing.strip())
        ctx = product_context(site, pid, tab, max(1, page))
        return render(request, "products.html", "products", items=items, q=q, fsite=fsite, ing=ing, sel=ctx)

    @app.post("/products/{site}/{pid}/collect")
    def product_recollect(request: Request, site: str, pid: str, images: str = Form(""), reviews: str = Form(""),
                          review_max: int = Form(250), review_sort: str = Form("balanced")):
        _check_site(site); _check_pid(pid)
        queue.add("collect", site, pid, {"images": bool(images), "reviews": bool(reviews),
                                         "review_max": max(1, min(review_max, 5000)),
                                         "review_sort": _clean_sort(review_sort)}, who(request))
        return go(request, "/collect")

    @app.get("/files/{site}/{pid}/{path:path}")
    def files(site: str, pid: str, path: str):
        _check_site(site); _check_pid(pid)
        root = (ops.images_root(db) / site / pid).resolve()
        target = (root / path).resolve()
        if root not in target.parents or not target.is_file():
            raise HTTPException(404)
        return FileResponse(target, headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/products/{site}/{pid}/export.zip")
    def export_zip(site: str, pid: str):
        _check_site(site); _check_pid(pid)
        s = store()
        if not s.get_product(site, pid):
            raise HTTPException(404)
        buf = io.BytesIO()
        with tempfile.TemporaryDirectory() as tmp:
            files_ = analyze.export(s, site, pid, tmp)
            md = report.build_markdown(s.get_product(site, pid), analyze.stats(s, site, pid),
                                       queue.latest_analysis(site, pid, "image"), queue.latest_analysis(site, pid, "review"))
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for f in files_:
                    z.write(f, Path(f).name)
                z.writestr(f"{site}_{pid}_report.md", md)
        name = f"{site}_{pid}.zip"
        return Response(buf.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": f"attachment; filename=\"{name}\""})

    # ── AI 분석 · 보고서 ─────────────────────────────
    def prompts() -> dict:
        # 입력칸은 늘 기본 지시문(커미티 양식용)으로 연다. 화면에서 고친 지시문은 그 분석 한 번에만 쓰고 저장하지 않는다.
        # 수집기는 팀 공용이라, 한 사람이 고친 글이 다른 사람의 다음 분석에 남지 않게 하기 위해서다(2026-12-14 사용자 결정).
        return {"image": ai.DEFAULT_IMAGE_PROMPT, "review": ai.DEFAULT_REVIEW_PROMPT}

    @app.get("/analysis", response_class=HTMLResponse)
    def analysis_page(request: Request, sel: str = "", q: str = "", asked: str = ""):
        items = store().list_products(q=q.strip())
        done = queue.analysed_products()
        for it in items:
            it["analysed"] = done.get((it["site"], it["product_id"]), {})
        ctx = None
        if ":" in sel:
            s_site, s_pid = sel.split(":", 1)
            if s_site in ADAPTERS:
                ctx = product_context(s_site, _check_pid(s_pid), "ai")
        conf = ai.ai_config(ops.load_config(config))
        recheck = rerun_info(ctx, conf.model) if ctx else {}
        asked = [k for k in asked.split(",") if k in ("image", "review")]
        return render(request, "analysis.html", "analysis", items=items, q=q, sel=ctx, prompts=prompts(),
                      ai_conf=conf, jobs=decorate(queue.recent(20, ("analyze",))), recheck=recheck, asked=asked)

    def rerun_info(ctx: dict, model: str) -> dict:
        """종류별로 지난 결과가 있거나 대기 중이면, 다시 누를 때 확인 창에 보일 내용.
        지난 분석과 재료(이미지·상품 정보·리뷰·지시문·모델)가 같으면 잘못 누른 것으로 보고 되묻는다(2026-12-15 사용자 요청)."""
        site, pid = ctx["site"], ctx["pid"]
        pending = queue.pending_analyses(site, pid)
        out = {}
        for kind in ("image", "review"):
            prev = ctx["img_analysis"] if kind == "image" else ctx["rev_analysis"]
            if not prev and kind not in pending:
                continue
            info = {"pending": kind in pending}
            if prev:
                if kind == "image":
                    now = ai.image_inputs(ctx["p"], ops.images_root(db) / site / pid)
                else:
                    now = ai.review_inputs(store().reviews(site, pid))
                default = ai.DEFAULT_IMAGE_PROMPT if kind == "image" else ai.DEFAULT_REVIEW_PROMPT
                changes, exact = ai.input_changes(kind, prev, now, default, model)
                info.update(when=(prev.get("created_at") or "")[:16], changes=changes, exact=exact)
            out[kind] = info
        return out

    @app.post("/analysis/{site}/{pid}")
    def analysis_run(request: Request, site: str, pid: str, kind: str = Form("both"),
                     prompt_image: str = Form(""), prompt_review: str = Form("")):
        _check_site(site); _check_pid(pid)
        kinds = ["image", "review"] if kind == "both" else [kind] if kind in ("image", "review") else []
        for k in kinds:
            text = (prompt_image if k == "image" else prompt_review).strip()
            default = ai.DEFAULT_IMAGE_PROMPT if k == "image" else ai.DEFAULT_REVIEW_PROMPT
            if _same_prompt(text, default):
                text = ""        # 기본 지시문 그대로면 작업에 글을 싣지 않고 실행 때의 기본값을 쓴다
            queue.add("analyze", site, pid, {"kind": k, "prompt": text}, who(request))
        return go(request, f"/analysis?sel={quote(site)}:{quote(pid)}" + (f"&asked={','.join(kinds)}" if kinds else ""))

    def report_md(site: str, pid: str) -> str:
        s = store()
        p = s.get_product(site, pid)
        if not p:
            raise HTTPException(404, "저장된 상품이 없어요.")
        return report.build_markdown(p, analyze.stats(s, site, pid), queue.latest_analysis(site, pid, "image"),
                                     queue.latest_analysis(site, pid, "review"))

    @app.get("/report/{site}/{pid}", response_class=HTMLResponse)
    def report_page(request: Request, site: str, pid: str):
        _check_site(site); _check_pid(pid)
        md = report_md(site, pid)
        lines = md.splitlines()
        return render(request, "report.html", "analysis", body=report.md_to_html("\n".join(lines[1:]), shift=0),
                      site=site, pid=pid, title=lines[0].lstrip("# ") if lines else pid,
                      has_image_analysis=bool(queue.latest_analysis(site, pid, "image")))

    @app.get("/report/{site}/{pid}/download")
    def report_download(site: str, pid: str):
        _check_site(site); _check_pid(pid)
        md = report_md(site, pid)
        return Response(md.encode("utf-8"), media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f"attachment; filename=\"{site}_{pid}_report.md\""})

    def _main_photo(site: str, pid: str, p: dict) -> bytes | None:
        """대표 이미지: 받아 둔 상품 사진 1번 → 받아 둔 썸네일 → 썸네일 주소에서 받아 저장. 못 구하면 None."""
        folder = ops.images_root(db) / site / pid
        try:
            m = json.loads((folder / "images.json").read_text(encoding="utf-8"))
            first = next((r["file"] for r in m.get("gallery") or [] if r.get("file")), "")
            if first and (folder / first).exists():
                return (folder / first).read_bytes()
        except (OSError, ValueError):
            pass
        cached = folder / "thumbnail.jpg"
        if cached.exists():
            return cached.read_bytes()
        url = p.get("image_url") or ""
        if not url.startswith("https://"):
            return None
        import urllib.request
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": p.get("url") or ""})
            with urllib.request.urlopen(req, timeout=10) as r:
                if not (r.headers.get("Content-Type") or "").startswith("image/"):
                    return None
                body = r.read(8_000_000)
        except OSError:
            return None
        folder.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(body)
        return body

    @app.get("/report/{site}/{pid}/pptx")
    def report_pptx(request: Request, site: str, pid: str):
        """신제품 커미티 양식(스킨케어5 Lab 사용자는 5랩 스터디 양식)에 분석 결과를 채운 PPT 초안. AI 를 다시 부르지 않는다.
        관리자는 form 쿼리로 양식을 직접 고를 수 있다."""
        _check_site(site); _check_pid(pid)
        p = store().get_product(site, pid)
        if not p:
            raise HTTPException(404, "저장된 상품이 없어요.")
        img = queue.latest_analysis(site, pid, "image") or {}
        rev = queue.latest_analysis(site, pid, "review") or {}
        conf = (ops.load_config(config) or {}).get("slides") or {}
        lab5_conf = conf.get("lab5") or {}
        user_name, user_team = who_profile(request)
        use_lab5 = slides.is_lab5_team(user_team, lab5_conf.get("teams"))
        # 관리자는 ?form=committee|lab5 로 소속과 다른 양식도 받는다(2026-12-20 사용자 요청). 그 밖의 사람은 소속대로만.
        form = (request.query_params.get("form") or "").strip().lower()
        if is_admin(request) and form in ("committee", "lab5"):
            use_lab5 = form == "lab5"
        try:
            if use_lab5:
                data = slides.build_lab5_pptx(
                    lab5_conf.get("template") or slides.LAB5_DEFAULT_TEMPLATE, p,
                    img.get("result") or "", rev.get("result") or "",
                    int(lab5_conf.get("slide") or slides.LAB5_DEFAULT_SLIDE),
                    lab5_conf.get("shapes"),
                    photo=_main_photo(site, pid, p),
                    author_name=user_name,
                    team_label=lab5_conf.get("team_label") or slides.LAB5_TEAM_LABEL,
                )
            else:
                data = slides.build_pptx(
                    conf.get("template") or slides.DEFAULT_TEMPLATE, p,
                    img.get("result") or "", rev.get("result") or "",
                    int(conf.get("slide") or slides.DEFAULT_SLIDE), conf.get("shapes"),
                    photo=_main_photo(site, pid, p), split=conf.get("split", slides.SPLIT),
                )
        except Exception as e:  # noqa: BLE001 - 링크를 눌러 온 사람에게 맨 500 대신 이유와 돌아갈 곳을 보여 준다
            known = isinstance(e, slides.SlideError)
            if not known:
                log.exception("PPTX 초안을 만들지 못했어요 (%s/%s)", site, pid)
            msg = str(e) if known else f"초안을 만들다 문제가 생겼어요({type(e).__name__}). 관리자에게 알려 주세요."
            resp = render(request, "message.html", "analysis", title="PPTX 내보내기", message=msg,
                          back=f"/analysis?sel={site}:{quote(pid)}")
            resp.status_code = 409 if known else 500
            return resp
        prefix = "lab5" if use_lab5 else "committee"
        name = f"{prefix}_{site}_{pid}_{time.strftime('%y%m%d')}.pptx"
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                        headers={"Content-Disposition": f"attachment; filename=\"{name}\""})

    return app


def _same_prompt(a: str, b: str) -> bool:
    """줄바꿈(브라우저는 CRLF 로 보낸다)과 앞뒤 공백만 다르면 같은 지시문."""
    return ai.norm_prompt(a) == ai.norm_prompt(b)


_VERSION = str(int(time.time()))


def _static_version() -> str:
    return _VERSION
