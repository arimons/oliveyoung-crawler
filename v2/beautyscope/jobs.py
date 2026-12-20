"""웹 화면용 작업 줄.

화면에서 누른 수집·검색·AI 분석을 SQLite 의 jobs 표에 쌓고, 뒤에서 도는 일꾼이 하나씩 처리한다.
- 줄은 두 개다: 사이트에 접속하는 일(net)과 AI 분석(ai). 리뷰를 오래 모으는 동안에도 AI 분석은 따로 돈다.
- 한 줄에서는 한 번에 하나씩만 돈다. 사이트 요청 간격과 하루 한도는 수집 엔진(http.Fetcher)이 그대로 지킨다.
- 중지는 단계 사이에서 확인한다(리뷰를 받는 도중에는 그 단계가 끝난 뒤 멈춘다).
- 서버가 다시 시작되면 돌던 작업은 '중단됨'으로 표시한다. 자동으로 다시 돌리지 않는다.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import traceback
from pathlib import Path
from typing import Callable, Optional

from . import ops
from .blocking import BlockedError, DailyCapReached, RateLimitedError, SignInRequired
from .cookies import CookieFileError

log = logging.getLogger("beautyscope.jobs")

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,              -- collect | search | analyze
    lane TEXT NOT NULL,              -- net | ai
    site TEXT, target TEXT, params TEXT,
    status TEXT NOT NULL,            -- queued | running | done | failed | cancelled
    step TEXT, result TEXT, error TEXT,
    cancel INTEGER NOT NULL DEFAULT 0,
    created_by TEXT, created_at TEXT, started_at TEXT, finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(lane, status, id);
CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    site TEXT NOT NULL, product_id TEXT NOT NULL,
    kind TEXT NOT NULL,              -- image | review
    model TEXT, prompt TEXT, result TEXT, meta TEXT, created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_analyses_product ON analyses(site, product_id, kind, id);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""

LANES = {"collect": "net", "search": "net", "analyze": "ai"}
ACTIVE = ("queued", "running")


class Cancelled(Exception):
    pass


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _loads(text):
    try:
        return json.loads(text) if text else None
    except (TypeError, ValueError):
        return None


class JobQueue:
    """jobs·analyses·settings 표를 다룬다. 연결은 부를 때마다 새로 연다(스레드마다 따로 쓰기 위해)."""

    def __init__(self, db: str | Path):
        self.db = str(db)
        Path(self.db).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db, timeout=30)
        c.row_factory = sqlite3.Row
        return c

    @staticmethod
    def _row(r) -> dict:
        d = dict(r)
        d["params"] = _loads(d.get("params")) or {}
        d["result"] = _loads(d.get("result"))
        return d

    # ── 작업 ─────────────────────────────────────────
    def add(self, kind: str, site: str = "", target: str = "", params: dict | None = None,
            created_by: str = "") -> int:
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO jobs(kind, lane, site, target, params, status, step, created_by, created_at) "
                "VALUES (?, ?, ?, ?, ?, 'queued', '대기 중', ?, ?)",
                (kind, LANES[kind], site, target, json.dumps(params or {}, ensure_ascii=False), created_by, _now()))
            return cur.lastrowid

    def get(self, job_id: int) -> Optional[dict]:
        with self._conn() as c:
            r = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return self._row(r) if r else None

    def recent(self, limit: int = 30, kinds: tuple[str, ...] = ()) -> list[dict]:
        sql, args = "SELECT * FROM jobs", []
        if kinds:
            sql += " WHERE kind IN (%s)" % ",".join("?" * len(kinds))
            args += list(kinds)
        sql += " ORDER BY CASE WHEN status IN ('queued','running') THEN 0 ELSE 1 END, id DESC LIMIT ?"
        with self._conn() as c:
            return [self._row(r) for r in c.execute(sql, (*args, limit)).fetchall()]

    def active_count(self) -> int:
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]

    def pending_analyses(self, site: str, product_id: str) -> set[str]:
        """그 상품에서 아직 대기·진행 중인 분석 종류(image·review)."""
        with self._conn() as c:
            rows = c.execute("SELECT params FROM jobs WHERE kind='analyze' AND site=? AND target=? "
                             "AND status IN ('queued','running')", (site, product_id)).fetchall()
        return {(_loads(r[0]) or {}).get("kind", "image") for r in rows}

    def cancel(self, job_id: int) -> None:
        with self._conn() as c:
            c.execute("UPDATE jobs SET status='cancelled', step='취소함', finished_at=? WHERE id=? AND status='queued'",
                      (_now(), job_id))
            c.execute("UPDATE jobs SET cancel=1, step='멈추는 중' WHERE id=? AND status='running'", (job_id,))

    def cancel_requested(self, job_id: int) -> bool:
        with self._conn() as c:
            r = c.execute("SELECT cancel FROM jobs WHERE id=?", (job_id,)).fetchone()
        return bool(r and r[0])

    def claim(self, lane: str) -> Optional[dict]:
        """그 줄에서 가장 오래 기다린 작업 하나를 '진행 중'으로 바꿔 가져간다."""
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            r = c.execute("SELECT id FROM jobs WHERE lane=? AND status='queued' ORDER BY id LIMIT 1", (lane,)).fetchone()
            if not r:
                c.execute("COMMIT")
                return None
            c.execute("UPDATE jobs SET status='running', step='시작', started_at=? WHERE id=?", (_now(), r[0]))
            c.execute("COMMIT")
        return self.get(r[0])

    def step(self, job_id: int, text: str) -> None:
        with self._conn() as c:
            c.execute("UPDATE jobs SET step=? WHERE id=? AND status='running'", (text, job_id))

    def finish(self, job_id: int, status: str, step: str, result=None, error: str = "") -> None:
        with self._conn() as c:
            c.execute("UPDATE jobs SET status=?, step=?, result=?, error=?, finished_at=? WHERE id=?",
                      (status, step, json.dumps(result, ensure_ascii=False) if result is not None else None,
                       error, _now(), job_id))

    def reset_interrupted(self) -> int:
        """서버가 꺼질 때 돌던 작업을 '중단됨'으로 바꾼다."""
        with self._conn() as c:
            cur = c.execute("UPDATE jobs SET status='failed', step='중단됨', error='서버가 다시 시작돼 멈췄어요. 다시 눌러 주세요.', "
                            "finished_at=? WHERE status='running'", (_now(),))
            return cur.rowcount

    # ── AI 분석 결과 ─────────────────────────────────
    def add_analysis(self, site: str, product_id: str, kind: str, model: str, prompt: str, result: str,
                     meta: dict | None = None) -> int:
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO analyses(site, product_id, kind, model, prompt, result, meta, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (site, product_id, kind, model, prompt, result, json.dumps(meta or {}, ensure_ascii=False), _now()))
            return cur.lastrowid

    def latest_analysis(self, site: str, product_id: str, kind: str) -> Optional[dict]:
        with self._conn() as c:
            r = c.execute("SELECT * FROM analyses WHERE site=? AND product_id=? AND kind=? ORDER BY id DESC LIMIT 1",
                          (site, product_id, kind)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["meta"] = _loads(d.get("meta")) or {}
        return d

    def analysed_products(self) -> dict[tuple[str, str], dict]:
        """(사이트, 상품번호) → {'image': 날짜, 'review': 날짜} 최신 분석 시각."""
        out: dict[tuple[str, str], dict] = {}
        with self._conn() as c:
            for r in c.execute("SELECT site, product_id, kind, MAX(created_at) FROM analyses GROUP BY site, product_id, kind"):
                out.setdefault((r[0], r[1]), {})[r[2]] = r[3]
        return out

    # ── 설정(마지막으로 쓴 프롬프트 등) ──────────────
    def setting(self, key: str, default: str = "") -> str:
        with self._conn() as c:
            r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r[0] if r and r[0] is not None else default

    def set_setting(self, key: str, value: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)", (key, value))


# ── 일꾼 ──────────────────────────────────────────────
class Runner:
    """작업 한 건을 실제로 처리한다. 화면 없이 테스트할 수 있게 일꾼 스레드와 나눠 둔다."""

    def __init__(self, queue: JobQueue, db: str | Path, config_path: str | Path = "beautyscope.json",
                 allow_browser: bool = False, session_factory: Callable | None = None, ai_chat: Callable | None = None):
        self.q = queue
        self.db = str(db)
        self.config_path = config_path
        self.allow_browser = allow_browser
        self.session_factory = session_factory   # 테스트에서 가짜 HTTP 세션을 넣을 때
        self.ai_chat = ai_chat                   # 테스트에서 가짜 AI 응답을 넣을 때

    def cfg(self) -> dict:
        return ops.load_config(self.config_path)

    def _adapter(self, site: str, cfg: dict):
        session = self.session_factory() if self.session_factory else None
        return ops.adapter_for(site, self.db, cfg, allow_browser=self.allow_browser, session=session)

    def _check(self, job: dict) -> None:
        if self.q.cancel_requested(job["id"]):
            raise Cancelled()

    def run(self, job: dict) -> None:
        jid = job["id"]
        try:
            handler = getattr(self, "do_" + job["kind"])
            result, summary = handler(job)
            self.q.finish(jid, "done", summary, result)
        except Cancelled:
            self.q.finish(jid, "cancelled", "멈춤")
        except BlockedError as e:
            self.q.finish(jid, "failed", "사이트가 봇 확인 화면을 보여 멈춤",
                          error=f"{e}. 이 사이트는 정해진 시간 동안 쉬어요(쿨다운).")
        except DailyCapReached as e:
            self.q.finish(jid, "failed", "오늘 요청 한도에 닿음", error=str(e))
        except RateLimitedError as e:
            self.q.finish(jid, "failed", "사이트가 요청을 너무 많다고 거절함", error=str(e))
        except SignInRequired as e:
            self.q.finish(jid, "failed", "로그인 쿠키가 만료돼 멈춤", error=str(e))
        except CookieFileError as e:
            self.q.finish(jid, "failed", "로그인 쿠키 파일 문제", error=str(e))
        except Exception as e:  # noqa: BLE001 - 화면에 원인을 보여 주고 다음 작업으로 넘어간다
            log.error("작업 %s 실패\n%s", jid, traceback.format_exc())
            self.q.finish(jid, "failed", "오류로 멈춤", error=f"{type(e).__name__}: {e}")

    # 수집: 상품 정보 → (상세 이미지) → (리뷰)
    def do_collect(self, job: dict):
        cfg, p = self.cfg(), job["params"]
        site, target = job["site"], job["target"]
        ad = self._adapter(site, cfg)
        self.q.step(job["id"], "상품 정보 받는 중")
        prod = ops.save_product(ad, target, details=True)
        pid = prod.product_id
        result = {"site": site, "product_id": pid, "name": prod.name, "brand": prod.brand,
                  "ingredients": bool(prod.ingredients), "detail_images": len(prod.detail_images),
                  "gallery": len((prod.extra or {}).get("gallery_images") or [])}
        if p.get("images", True):
            self._check(job)
            self.q.step(job["id"], "이미지 받는 중")
            m = ops.collect_images(ad, cfg, self.db, pid, max_height=int(p.get("max_height") or 65000),
                                   session=self.session_factory() if self.session_factory else None)
            if m:
                result["pieces_ok"] = sum(1 for r in m["pieces"] if r["file"])
                result["merged"] = len(m["merged"])
                result["gallery_ok"] = sum(1 for r in m["gallery"] if r["file"])
        if p.get("reviews", True):
            self._check(job)
            self.q.step(job["id"], "리뷰 받는 중")
            got, added, known = ops.collect_reviews(
                ad, pid, since=p.get("since") or None,
                max_reviews=int(p.get("review_max") or 250),
                sort=p.get("review_sort") or "balanced",
            )
            result.update(reviews_got=got, reviews_added=added, reviews_before=known,
                          reviews_stop=getattr(ad, "last_review_stop", ""))
        parts = [f"전성분 {'있음' if result['ingredients'] else '없음'}"]
        if result.get("gallery_ok"):
            parts.append(f"사진 {result['gallery_ok']}장")
        if result.get("pieces_ok"):                      # 상세 페이지는 한국 사이트에만 있어 0장이면 쓰지 않는다
            parts.append(f"상세 페이지 {result['pieces_ok']}장")
        if "reviews_added" in result:
            stop = result.get("reviews_stop")
            parts.append(f"새 리뷰 {result['reviews_added']}개" + (f" ({stop})" if stop else ""))
        return result, "완료 · " + ", ".join(parts)

    def do_search(self, job: dict):
        cfg, p = self.cfg(), job["params"]
        ad = self._adapter(job["site"], cfg)
        self.q.step(job["id"], "검색하는 중")
        if p.get("ranking"):
            items = ad.ranking(limit=int(p.get("limit") or 20))
        else:
            items = ad.search(job["target"], limit=int(p.get("limit") or 20))
        # 검색 결과는 상품 DB에 넣지 않는다(2026-12-14 사용자 결정). 고른 것만 수집해 DB에 담는다.
        rows = [{"site": it.site, "product_id": it.product_id, "url": it.url, "name": it.name, "brand": it.brand,
                 "price": it.price, "currency": it.currency,
                 "rating": round(it.rating, 2) if isinstance(it.rating, float) else it.rating, "review_count": it.review_count,
                 "image_url": it.image_url, "sponsored": bool((it.extra or {}).get("sponsored"))} for it in items]
        return rows, f"완료 · {len(rows)}개 찾음"

    def do_analyze(self, job: dict):
        from . import ai, analyze
        from .store import Store
        cfg, p = self.cfg(), job["params"]
        site, pid, kind = job["site"], job["target"], p.get("kind", "image")
        conf = ai.ai_config(cfg)
        raw_chat = self.ai_chat or (lambda messages, max_tokens=4000: ai.chat(conf, messages, max_tokens))
        chat = lambda messages, max_tokens=4000: ai.clean_text(raw_chat(messages, max_tokens))  # noqa: E731
        store = Store(self.db)
        product = store.get_product(site, pid)
        if not product:
            raise ValueError("저장된 상품이 없어요. 먼저 수집해 주세요.")
        prompt = p.get("prompt") or (ai.DEFAULT_IMAGE_PROMPT if kind == "image" else ai.DEFAULT_REVIEW_PROMPT)
        progress = lambda text: (self._check(job), self.q.step(job["id"], text))  # noqa: E731
        if kind == "image":
            folder = ops.images_root(self.db) / site / pid
            text, meta = ai.analyze_images(chat, conf, product, folder, prompt, progress)
        else:
            reviews = store.reviews(site, pid)
            text, meta = ai.analyze_reviews(chat, conf, product, reviews, analyze.stats(store, site, pid),
                                            prompt, progress)
        aid = self.q.add_analysis(site, pid, kind, conf.model, prompt, text, meta)
        label = "이미지" if kind == "image" else "리뷰"
        return {"analysis_id": aid, "site": site, "product_id": pid, "kind": kind}, f"완료 · {label} 분석 저장"


class Worker(threading.Thread):
    """한 줄(net 또는 ai)의 작업을 차례로 처리하는 뒷단 스레드."""

    def __init__(self, runner: Runner, lane: str, idle: float = 1.0):
        super().__init__(name=f"beautyscope-{lane}", daemon=True)
        self.runner, self.lane, self.idle = runner, lane, idle
        self._halt = threading.Event()

    def stop(self) -> None:
        self._halt.set()

    def run(self) -> None:
        while not self._halt.is_set():
            try:
                job = self.runner.q.claim(self.lane)
            except sqlite3.Error:
                log.exception("작업 줄 읽기 실패")
                job = None
            if job is None:
                self._halt.wait(self.idle)
                continue
            self.runner.run(job)
