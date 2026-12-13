"""상세 설명 이미지: 내려받기 → 세로로 이어 붙이기 → 너무 길면 나누기.

한국 쇼핑몰의 상품 설명은 긴 그림 한 장을 여러 조각으로 잘라 차례로 붙여 둔 경우가 많다.
조각 그대로는 문장이 중간에 끊기므로, 화면 순서대로 다시 이어 붙여야 읽을 수 있다.

- 예전 코드(src/product_detail_crawler.py 의 download_and_merge_images, conservative 모드)를 브라우저 없이 옮긴 것.
- 한 파일 높이는 max_height(기본 65,000px, JPEG 한도 65,535px 아래)를 넘지 않게, 가능하면 조각 경계에서 나눈다.
  조각 하나가 그보다 길면 그 조각을 잘라서 나눈다.
- 이미지를 AI 로 읽는 분석은 여기서 하지 않는다 (수집과 분리). 결과 폴더의 images.json 을 분석 단계가 읽는다.
"""
from __future__ import annotations

import json
import logging
import time
from io import BytesIO
from pathlib import Path

log = logging.getLogger("beautyscope.images")

MAX_JPEG_SIDE = 65000
EXTS = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp"}


def _ext_for(url: str, content_type: str) -> str:
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in EXTS:
        return EXTS[ct]
    tail = url.split("?")[0].rsplit(".", 1)
    return "." + tail[1].lower() if len(tail) == 2 and len(tail[1]) <= 4 else ".jpg"


def download(fetcher, urls: list[str], out_dir: Path, referer: str = "") -> list[dict]:
    """주소 목록을 순서대로 받아 out_dir/001.jpg … 로 저장. 이미 받은 파일은 다시 받지 않는다.

    돌려주는 값: [{"index", "url", "file", "status"}] (실패한 것도 순서를 지키려고 남긴다)
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for i, url in enumerate(urls, 1):
        stem = f"{i:03d}"
        existing = [p for p in out_dir.glob(stem + ".*") if p.stat().st_size > 0]
        if existing:
            rows.append({"index": i, "url": url, "file": existing[0].name, "status": "cached"})
            continue
        r = fetcher.request("GET", url, referer=referer or None, expect_html=False, binary=True,
                            headers={"Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"})
        ctype = next((v for k, v in r.headers.items() if k.lower() == "content-type"), "")
        if r.status >= 400 or not r.content or "html" in ctype.lower():
            log.warning("상세 이미지 %d번을 못 받았어요 (HTTP %s): %s", i, r.status, url)
            rows.append({"index": i, "url": url, "file": "", "status": f"HTTP {r.status}"})
            continue
        name = stem + _ext_for(url, ctype)
        (out_dir / name).write_bytes(r.content)
        rows.append({"index": i, "url": url, "file": name, "status": "ok"})
    return rows


def _open_rgb(path: Path):
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = 400_000_000   # 상세 이미지는 세로로 아주 긴 경우가 있다
    img = Image.open(path)
    img.load()
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, "white")
        bg.paste(img, mask=img.split()[-1])
        return bg
    return img.convert("RGB") if img.mode != "RGB" else img


def plan_parts(heights: list[int], max_height: int) -> list[list[tuple[int, int, int]]]:
    """조각 높이 목록 → 파일별로 (조각 번호, 위 y, 아래 y) 목록. 조각 경계에서 나누고, 긴 조각은 잘라서 나눈다."""
    parts: list[list[tuple[int, int, int]]] = []
    cur: list[tuple[int, int, int]] = []
    used = 0
    for idx, h in enumerate(heights):
        top = 0
        while top < h:
            room = max_height - used
            take = h - top
            if take > room:
                if cur and top == 0 and h <= max_height:
                    # 조각 하나가 통째로 다음 파일에 들어가면 자르지 않는다
                    parts.append(cur)
                    cur, used = [], 0
                    continue
                take = room
            cur.append((idx, top, top + take))
            used += take
            top += take
            if used >= max_height:
                parts.append(cur)
                cur, used = [], 0
    if cur:
        parts.append(cur)
    return parts


def merge(files: list[Path], out_base: Path, max_height: int = MAX_JPEG_SIDE, quality: int = 90) -> list[str]:
    """이미지 파일들을 순서대로 세로로 이어 붙여 out_base_part1.jpg … 로 저장. 폭이 다르면 가운데 맞춤."""
    from PIL import Image
    max_height = max(500, min(int(max_height), MAX_JPEG_SIDE))
    imgs = []
    for f in files:
        try:
            imgs.append(_open_rgb(f))
        except Exception as e:
            log.warning("이미지 파일을 열지 못해 건너뜀 (%s): %s", f.name, e)
    if not imgs:
        return []
    out_base.parent.mkdir(parents=True, exist_ok=True)
    for old in out_base.parent.glob(out_base.name + "_part*.jpg"):
        old.unlink()   # 다시 만들 때 예전 조각 수가 더 많았으면 남지 않게
    layout = plan_parts([im.height for im in imgs], max_height)
    saved = []
    for n, part in enumerate(layout, 1):
        width = max(imgs[i].width for i, _, _ in part)
        height = sum(b - a for _, a, b in part)
        canvas = Image.new("RGB", (width, height), "white")
        y = 0
        for i, a, b in part:
            im = imgs[i]
            piece = im if (a, b) == (0, im.height) else im.crop((0, a, im.width, b))
            canvas.paste(piece, ((width - im.width) // 2, y))
            y += b - a
        path = Path(f"{out_base}_part{n}.jpg")
        canvas.save(path, "JPEG", quality=quality, optimize=True)
        saved.append(str(path))
    return saved


def collect(fetcher, site: str, product: dict, root: Path, max_height: int = MAX_JPEG_SIDE,
            do_merge: bool = True, referer: str = "") -> dict:
    """한 상품의 상세 이미지를 root/<site>/<상품번호>/pieces 에 받고 이어 붙이고, 상품 사진 갤러리는
    gallery/ 에 따로 받은 뒤, 같은 폴더에 images.json 을 남긴다."""
    pid = product["product_id"]
    urls = product.get("detail_images") or []
    folder = root / site / pid
    pieces = folder / "pieces"
    rows = download(fetcher, urls, pieces, referer=referer) if urls else []
    files = [pieces / r["file"] for r in rows if r["file"]]
    merged = merge(files, folder / pid, max_height=max_height) if do_merge and files else []
    # 상품 사진 갤러리(세포라·얼타·아마존): 한 장씩 따로 보는 사진이라 이어 붙이지 않는다
    gallery_urls = (product.get("extra") or {}).get("gallery_images") or []
    gallery = download(fetcher, gallery_urls, folder / "gallery", referer=referer) if gallery_urls else []
    manifest = {
        "site": site, "product_id": pid, "name": product.get("name", ""), "brand": product.get("brand", ""),
        "collected_at": time.strftime("%Y-%m-%d %H:%M:%S"), "max_height": max_height,
        "pieces": [{**r, "file": f"pieces/{r['file']}" if r["file"] else ""} for r in rows],
        "merged": [Path(m).name for m in merged],
        "gallery": [{**r, "file": f"gallery/{r['file']}" if r["file"] else ""} for r in gallery],
    }
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "images.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest["folder"] = str(folder)
    return manifest

