#!/usr/bin/env python3
"""
Săn vé Avengers: Doomsday tại 2 rạp — báo về iPhone MỌI THAY ĐỔI suất chiếu:
  - Galaxy CineX Thiso Mall Sala  (mở trang lịch chiếu bằng trình duyệt ẩn, đọc dữ liệu trang tự tải)
  - CGV Vạn Hạnh Mall             (đọc trực tiếp HTTP)

Báo khi: rạp mở cổng bán vé, mở NGÀY mới, mở ĐỊNH DẠNG mới (2D/IMAX/...), thêm suất, huỷ/đổi suất.
Thông báo: app ntfy trên iPhone (+ Bark tuỳ chọn).

    python rap_tracker.py --test-push                 # gửi thử về iPhone
    python rap_tracker.py --once                      # quét 1 lần
    python rap_tracker.py                             # chạy liên tục mỗi 60s
    python rap_tracker.py --hours 5.75                # chạy liên tục 5h45 rồi thoát (dùng trên GitHub)
    python rap_tracker.py --once --dry-run --movie "dune" --cgv-url https://www.cgv.vn/default/<phim>.html
                                                      # thử với phim khác, chỉ in ra, không push
Cấu hình: rap_config.json hoặc biến môi trường NTFY_TOPIC / BARK_KEY.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import secrets
import sys
import time
import traceback
import urllib.request
from collections import defaultdict
from pathlib import Path

import doomsday_tracker as cgv  # phần đọc lịch CGV đã viết & kiểm tra

HERE = Path(__file__).resolve().parent
CONFIG_FILE = HERE / "rap_config.json"
STATE_FILE = Path(os.environ.get("STATE_FILE", HERE / "rap_state.json"))
LOG_FILE = HERE / "rap_tracker.log"
VN = dt.timezone(dt.timedelta(hours=7))

DEFAULT_CONFIG = {
    "ntfy_server": "https://ntfy.sh",
    "ntfy_topic": "",
    "bark_key": "",
    "interval_seconds": 60,
    "cgv_site_keywords": ["van hanh"],
    "galaxy_cinema_keywords": ["sala"],
    "movie_regex": r"doomsday|ng[aà]y t[aậ]n th[eế]",
    "cgv_movie_url": "https://www.cgv.vn/default/avengers-doomsday.html",
    "galaxy_book_url": "https://www.galaxycine.vn/dat-ve/avengers-doomsday/",
    "cgv_scan_days": 30,
}
GALAXY_PAGE = "https://www.galaxycine.vn/lich-chieu/"
DRY_RUN = False


def now_vn() -> dt.datetime:
    return dt.datetime.now(VN)


def log(msg: str) -> None:
    line = f"[{now_vn():%Y-%m-%d %H:%M:%S}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def load_json(path: Path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def load_config() -> dict:
    cfg = DEFAULT_CONFIG | load_json(CONFIG_FILE, {})
    cfg["ntfy_topic"] = os.environ.get("NTFY_TOPIC") or cfg["ntfy_topic"]
    cfg["bark_key"] = os.environ.get("BARK_KEY") or cfg["bark_key"]
    if not cfg["ntfy_topic"]:
        cfg["ntfy_topic"] = "doomsday-" + secrets.token_hex(6)
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


# ------------------------------------------------------------------ push ----
def post_json(url: str, payload: dict) -> None:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=15).read()


def push(cfg: dict, title: str, body: str, url: str = "", level: str = "urgent") -> None:
    """level: urgent (kêu to, xuyên Focus) | normal | low"""
    if DRY_RUN:
        log(f"[DRY-RUN, không gửi] {title}\n{body}\n-> {url}")
        return
    prio = {"urgent": 5, "normal": 3, "low": 2}[level]
    sent = False
    try:
        post_json(cfg["ntfy_server"], {
            "topic": cfg["ntfy_topic"], "title": title, "message": body[:3800], "priority": prio,
            "tags": ["rotating_light"] if level == "urgent" else ["movie_camera"],
            **({"click": url} if url else {}),
        })
        sent = True
    except Exception as e:
        log(f"! ntfy lỗi: {e}")
    if cfg.get("bark_key"):
        try:
            post_json("https://api.day.app/push", {
                "device_key": cfg["bark_key"], "title": title, "body": body[:1000],
                "level": "critical" if level == "urgent" else "active", "volume": 10,
                "group": "doomsday", **({"url": url} if url else {}),
            })
            sent = True
        except Exception as e:
            log(f"! Bark lỗi: {e}")
    if os.name == "nt":
        cgv.notify_windows(title, body)
    log(f"PUSH {'OK' if sent else 'THẤT BẠI'}: {title} | {body[:300]}")


# ------------------------------------------------------- so sánh thay đổi ---
def ddmm(d: str) -> str:
    return f"{d[8:10]}/{d[5:7]}"


def diff(old: dict, new: dict, today: str) -> dict:
    """old/new: {id: {"date","time","fmt"}} -> mô tả thay đổi."""
    added = {k: v for k, v in new.items() if k not in old}
    # suất ngày đã qua / hôm nay tự biến mất khi chiếu xong -> không tính là huỷ
    removed = {k: v for k, v in old.items() if k not in new and v["date"] > today}
    old_dates = {v["date"] for v in old.values()}
    old_fmts = {(v["date"], v["fmt"]) for v in old.values()}
    new_dates = sorted({v["date"] for v in added.values()} - old_dates)
    new_fmts = sorted({(v["date"], v["fmt"]) for v in added.values()} - old_fmts)
    return {"added": added, "removed": removed, "new_dates": new_dates, "new_fmts": new_fmts}


def confirm_removals(old: dict, snap: dict, state: dict, key: str, scanned=None) -> dict:
    """Suất biến mất phải vắng mặt 2 lượt liên tiếp mới coi là huỷ — tránh báo động giả khi trang
    trục trặc trả thiếu dữ liệu 1 lần (rồi lượt sau lại báo 'suất mới').
    scanned: hàm (entry) -> bool, cho biết entry có thuộc phần được quét lượt này không (None = tất cả)."""
    pend, new_pend = state.get(key, {}), {}
    for k, v in old.items():
        if k in snap or (scanned is not None and not scanned(v)):
            continue
        c = pend.get(k, 0) + 1
        if c < 2:
            snap[k] = v          # giữ lại thêm 1 lượt để xác nhận
            new_pend[k] = c
    state[key] = new_pend
    return snap


def describe(ch: dict) -> str:
    lines = []
    if ch["new_dates"]:
        lines.append("📅 NGÀY MỚI MỞ: " + ", ".join(ddmm(d) for d in ch["new_dates"]))
    nf = [f"{ddmm(d)} {f}" for d, f in ch["new_fmts"] if d not in ch["new_dates"]]
    if nf:
        lines.append("🆕 ĐỊNH DẠNG MỚI: " + "; ".join(nf))
    groups = defaultdict(list)
    for v in ch["added"].values():
        groups[(v["date"], v["fmt"])].append(v["time"])
    if groups:
        lines.append(f"➕ {len(ch['added'])} suất mới:")
        for (d, f), times in sorted(groups.items()):
            lines.append(f"• {ddmm(d)} {f}: {', '.join(sorted(times))}")
    rg = defaultdict(list)
    for v in ch["removed"].values():
        rg[(v["date"], v["fmt"])].append(v["time"])
    if rg:
        lines.append(f"➖ {len(ch['removed'])} suất bị huỷ/đổi:")
        for (d, f), times in sorted(rg.items()):
            lines.append(f"• {ddmm(d)} {f}: {', '.join(sorted(times))}")
    return "\n".join(lines)


def title_for(cinema: str, ch: dict) -> str:
    parts = []
    if ch["new_dates"]:
        parts.append("mở ngày " + ", ".join(ddmm(d) for d in ch["new_dates"]))
    elif ch["new_fmts"]:
        parts.append("định dạng mới")
    if ch["added"]:
        parts.append(f"+{len(ch['added'])} suất")
    if ch["removed"]:
        parts.append(f"-{len(ch['removed'])} suất")
    return f"{cinema}: " + ", ".join(parts)


# ------------------------------------------------------------------- CGV ----
def snapshot_cgv(cfg: dict, state: dict) -> tuple[dict | None, str]:
    """Trả (snapshot, link đặt vé). snapshot=None nếu CGV chưa mở cổng bán vé."""
    state["cgv_runs"] = state.get("cgv_runs", 0) + 1
    # trang danh sách phim chỉ quét 15 phút/lần cho nhẹ (tránh CGV chặn bot)
    codes = cgv.find_movie_codes([cfg["cgv_movie_url"]], cgv.TITLE_REGEX,
                                 scan_listings=state["cgv_runs"] % 15 == 1)
    if cfg["cgv_movie_url"] not in cgv.MOVIE_URLS:   # chế độ thử với phim khác
        codes = {c: t for c, t in codes.items() if t != "AVENGERS: NGÀY TẬN THẾ"}
    if not codes:
        return None, cfg["cgv_movie_url"]
    keys = [cgv.fold(k) for k in cfg["cgv_site_keywords"]]
    today = now_vn().date()
    old = state.get("cgv_snap", {})
    last = max([dt.date.fromisoformat(v["date"]) for v in old.values()] + [today])
    end = min(max(dt.date(2026, 12, 24), last + dt.timedelta(days=3)), today + dt.timedelta(days=30))
    days = [today + dt.timedelta(days=i) for i in range((end - today).days + 1)]
    per = 8  # mỗi lượt quét tối đa 8 ngày, xoay vòng -> nhẹ, tránh bị CGV chặn bot
    g = state["cgv_runs"] % max(1, -(-len(days) // per))
    batch = {d.isoformat() for d in days[g * per:(g + 1) * per]}
    snap = {k: v for k, v in old.items() if v["date"] not in batch}  # giữ ngày không quét lượt này
    link = cfg["cgv_movie_url"]
    for code in codes:
        for d in sorted(batch):
            shows = cgv.fetch_schedule(code, dt.date.fromisoformat(d))  # lỗi -> bỏ cả lượt
            for s in shows:
                if any(k in cgv.fold(s.site) for k in keys):
                    snap[s.key] = {"date": s.date, "time": s.time, "fmt": s.fmt or s.hall}
                    if link == cfg["cgv_movie_url"]:
                        link = s.url
            time.sleep(0.5)
    return snap, link


def check_cgv(cfg: dict, state: dict) -> list[tuple]:
    alerts = []
    snap, link = snapshot_cgv(cfg, state)
    if snap is None:
        return alerts
    if not state.get("cgv_open"):
        state["cgv_open"] = True
        alerts.append(("🚨 CGV ĐÃ MỞ CỔNG ĐẶT VÉ!",
                       "CGV vừa mở bán Avengers: Doomsday. Vào đặt ngay!", cfg["cgv_movie_url"], "urgent"))
    ch = diff(state.get("cgv_snap", {}), snap, now_vn().date().isoformat())
    if ch["added"] or ch["removed"]:
        alerts.append(("🎬 " + title_for("CGV Vạn Hạnh", ch), describe(ch), link,
                       "urgent" if ch["added"] else "normal"))
    state["cgv_snap"] = snap
    return alerts


# ----------------------------------------------------- CGV qua Moveek (cloud) ---
# CGV chặn máy chủ nước ngoài. Moveek là đối tác bán vé của CGV, trang công khai của họ
# hiển thị lại lịch CGV và đọc được từ cloud. Giờ/ngày chính xác; nhãn định dạng có thể lệch
# (vd Moveek ghi "2D" cho suất IMAX).
MOVEEK = "https://moveek.com"
MOVEEK_SUAT = re.compile(
    r'<a href="(/dat-ve/[^"]+)"[^>]*?data-reference="([^"]+)"[^>]*?data-starts-at="(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})'
    r'[^>]*?data-format="([^"]*)".*?<span class="sr-only">,\s*([^,<]*)', re.S)


def moveek_page(path: str) -> str:
    return cgv.http(MOVEEK + path)


def moveek_parse(html_text: str, movie_re: re.Pattern) -> dict:
    """{reference: {date,time,fmt,url}} cho các suất của phim khớp movie_re."""
    out = {}
    for block in re.split(r"<details\b", html_text)[1:]:
        m = re.search(r'href="/phim/([^"/]+)/?"[^>]*>\s*([^<]*)<', block)
        if not m or not movie_re.search(f"{m.group(1)} {m.group(2)}"):
            continue
        for url, ref, d, t, fcode, label in MOVEEK_SUAT.findall(block):
            out[ref] = {"date": d, "time": t, "fmt": label.strip() or fcode, "url": MOVEEK + url}
    return out


def check_cgv_moveek(cfg: dict, state: dict) -> list[tuple]:
    alerts = []
    movie_re = re.compile(cfg["movie_regex"], re.I)
    slug = cfg.get("moveek_cgv_slug", "cgv-su-van-hanh")
    today = now_vn().date().isoformat()
    first = moveek_page(f"/rap/{slug}")
    if "data-starts-at" not in first:
        raise RuntimeError("Moveek trả trang không có suất chiếu nào — có thể trang đổi cấu trúc")
    dates = sorted(set(re.findall(r'href="\?date=(\d{4}-\d{2}-\d{2})"', first)) | {today})
    known = set(state.get("mv_dates", []))
    new_dates = [d for d in dates if d not in known]
    # mỗi lượt: hôm nay (đã có) + ngày mới xuất hiện + xoay vòng 3 ngày còn lại -> nhẹ cho Moveek
    rest = [d for d in dates if d != today and d not in new_dates]
    k = state["mv_runs"] = state.get("mv_runs", 0) + 1
    rot = [rest[(k * 3 + i) % len(rest)] for i in range(min(3, len(rest)))] if rest else []
    fetched = {today: first}
    for d in dict.fromkeys(new_dates + rot):
        if d != today:
            fetched[d] = moveek_page(f"/rap/{slug}?date={d}")
            time.sleep(0.5)
    old = state.get("cgvmv_snap", {})
    snap = {k2: v for k2, v in old.items() if v["date"] not in fetched}
    for d, page in fetched.items():
        for ref, s in moveek_parse(page, movie_re).items():
            if s["date"] == d:
                snap[ref] = s
    state["mv_dates"] = [d for d in dates if d >= today]
    if snap and not state.get("cgvmv_open"):
        state["cgvmv_open"] = True
        first_s = min(snap.values(), key=lambda s: (s["date"], s["time"]))
        alerts.append(("🚨 CGV VẠN HẠNH ĐÃ CÓ SUẤT DOOMSDAY!",
                       "Moveek (đối tác bán vé của CGV) vừa hiện suất Doomsday ở CGV Vạn Hạnh. Vào đặt ngay!",
                       first_s["url"], "urgent"))
    ch = diff({k2: v for k2, v in old.items()}, snap, today)
    if ch["added"] or ch["removed"]:
        link = min(ch["added"].values(), key=lambda s: (s["date"], s["time"]))["url"] if ch["added"] \
            else cfg["cgv_movie_url"]
        alerts.append(("🎬 " + title_for("CGV Vạn Hạnh", ch), describe(ch), link,
                       "urgent" if ch["added"] else "normal"))
    state["cgvmv_snap"] = snap
    return alerts


# ------------------------------------------------------- CGV qua MoMo (cloud) ---
# MoMo bán vé CGV, hiện 14 ngày tới, có số ghế trống & mã suất trùng với CGV. Trang MoMo tự gọi API
# (có mã ký riêng) nên ta mở trang bằng trình duyệt thật và bấm như người dùng:
# vị trí = Vạn Hạnh Mall -> "Gần bạn" (xếp theo khoảng cách, nên rạp có suất gần nhất -> CGV Sư Vạn Hạnh
# luôn ở đầu nếu có suất) -> bấm từng ngày. KHÔNG lọc theo chuỗi rạp: nút "CGV" chỉ hiện khi CGV đã có suất.
MOMO_FILM_URL = "https://www.momo.vn/cinema/avengers-doomsday-24853"
VAN_HANH_GPS = {"latitude": 10.7706, "longitude": 106.6696}


def momo_fetch(gx: "Galaxy", url: str, from_date: str, title_word: str = "avengers") -> tuple[list | None, dict]:
    """Trả (danh sách ngày MoMo có, {ngày: dữ liệu JSON}). (None, {}) nếu trang chưa có mục Lịch chiếu."""
    gx._ensure()
    ctx = gx.browser.new_context(locale="vi-VN", timezone_id="Asia/Ho_Chi_Minh",
                                 geolocation=VAN_HANH_GPS, permissions=["geolocation"])
    got: list[tuple[dict, dict]] = []

    def on_resp(r):
        if "film/session" in r.url and r.request.method == "POST":
            try:
                got.append((json.loads(r.request.post_data or "{}"), r.json()))
            except Exception:
                pass

    def qdate(q: dict, days: list) -> str:
        d = (q.get("Date") or "")[:10]
        return d or (days[0] if days else "")      # không gửi ngày = ngày đang chọn mặc định (ngày đầu)

    def wait_for(pred, timeout_ms=20000):
        for _ in range(timeout_ms // 250):
            for req, data in reversed(got):
                if pred(req, data):
                    return data
            page.wait_for_timeout(250)
        return None

    try:
        page = ctx.new_page()
        page.on("response", on_resp)
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_selector("h1", timeout=30000)
        if title_word not in (page.title() + page.inner_text("h1")).lower():
            raise RuntimeError("Trang MoMo không phải trang phim Doomsday — có thể đổi địa chỉ")
        sec = page.locator("#phimLichChieu")
        page.mouse.wheel(0, 3000)               # khung lịch chiếu có thể chỉ hiện khi cuộn tới
        try:
            sec.wait_for(timeout=15000)
        except Exception:
            return None, {}                     # trang chưa có khung Lịch chiếu = chưa mở bán trên MoMo
        sec.scroll_into_view_if_needed(timeout=15000)
        if wait_for(lambda q, d: True, 30000) is None:
            raise RuntimeError("MoMo có mục Lịch chiếu nhưng không tải được dữ liệu")
        sec.get_by_text("Gần bạn", exact=True).first.click(timeout=15000)
        near = wait_for(lambda q, d: q.get("Lat"))
        if near is None:
            raise RuntimeError("MoMo không trả dữ liệu sau khi chọn 'Gần bạn'")
        days = [d[:10] for d in (near.get("Data") or {}).get("ShowTimes") or []]
        slides = sec.locator(".swiper-slide div.cursor-pointer")
        texts = [t.replace("\n", " ").strip() for t in slides.all_inner_texts()]
        out, failed = {}, []
        for d in days:
            if d < from_date:
                continue
            pred = lambda q, js, d=d: q.get("Lat") and qdate(q, days) == d
            data = wait_for(pred, 0)            # đã có sẵn (vd ngày MoMo tự chọn) -> khỏi bấm
            if data is None:
                day_no = str(int(d[8:10]))
                idx = next((i for i, t in enumerate(texts)
                            if re.fullmatch(rf"(hôm nay|thứ \d|chủ nhật)\s*{day_no}", t, re.I)), None)
                if idx is None:
                    failed.append(d)
                    continue
                slides.nth(idx).dispatch_event("click")
                data = wait_for(pred, 15000)
            if data is None:
                failed.append(d)
            else:
                out[d] = data
            page.wait_for_timeout(300)
        wanted = [d for d in days if d >= from_date]
        if wanted and not out:
            raise RuntimeError(f"MoMo không tải được ngày nào ({', '.join(failed)})")
        if failed:
            log(f"  MoMo: bỏ qua các ngày tải không kịp: {', '.join(failed)}")
        return days, out
    finally:
        ctx.close()


def momo_find_pages(gx: "Galaxy", slug_regex: str) -> list[str]:
    """Quét danh sách phim MoMo, trả mọi trang phim có slug khớp (vd trang suất chiếu sớm riêng)."""
    gx._ensure()
    ctx = gx.browser.new_context(locale="vi-VN", timezone_id="Asia/Ho_Chi_Minh")
    try:
        page = ctx.new_page()
        page.goto("https://www.momo.vn/cinema", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2000)
        html_text = page.content()
    finally:
        ctx.close()
    rx = re.compile(slug_regex, re.I)
    slugs = set(re.findall(r'href="(?:https://www\.momo\.vn)?/cinema/([a-z0-9-]+-\d+)"', html_text))
    if len(slugs) < 10:
        raise RuntimeError(f"danh sách phim MoMo quá ít ({len(slugs)})")
    return sorted(f"https://www.momo.vn/cinema/{sl}" for sl in slugs if rx.search(sl))


def check_cgv_momo(cfg: dict, state: dict, gx: "Galaxy") -> list[tuple]:
    alerts = []
    today = now_vn().date().isoformat()
    keys = [cgv.fold(k) for k in cfg["cgv_site_keywords"]]
    main_url = cfg.get("momo_film_url", MOMO_FILM_URL)
    runs = state["momo_runs"] = state.get("momo_runs", 0) + 1
    if runs % 10 == 1 and "momo_film_url" not in cfg:        # ~10 phút/lần tìm trang Doomsday mới
        try:
            found = momo_find_pages(gx, cfg.get("momo_slug_regex", r"doomsday|ngay-tan-the"))
            extra = sorted(set(found) - {main_url} - set(state.get("momo_urls", [])))
            if extra:
                log(f"  MoMo: thấy thêm trang Doomsday: {extra}")
            state["momo_urls"] = sorted(set(state.get("momo_urls", [])) | set(found) - {main_url})
        except Exception as e:
            log(f"  MoMo: không quét được danh sách phim ({e}) — bỏ qua lượt này")
    urls = [main_url] + [u for u in state.get("momo_urls", []) if u != main_url]
    pages = []                    # (url, days, data)
    for u in urls:
        try:
            days_u, data_u = momo_fetch(gx, u, cfg.get("momo_from", "2026-12-15"),
                                        cfg.get("momo_title_word", "avengers"))
        except Exception:
            if u == main_url:
                raise
            log(f"  MoMo: trang phụ {u} lỗi lượt này")
            continue
        pages.append((u, days_u, data_u))
    days = sorted({d for _, du, _ in pages if du for d in du})
    has = any(du is not None for _, du, _ in pages)
    state["momo_has_schedule"] = has
    if not has:
        return alerts   # MoMo chưa mở mục Lịch chiếu cho Doomsday
    scanned_pairs = {(u, d) for u, du, dat in pages if du is not None for d in dat}
    data = {}
    for u, du, dat in pages:
        for d, js in (dat or {}).items():
            data.setdefault(d, []).append((u, js))
    old = state.get("cgvmomo_snap", {})
    in_scan = lambda v: (v.get("src", main_url), v["date"]) in scanned_pairs
    snap = {k: v for k, v in old.items() if not in_scan(v)}
    for d, src, js in ((d, src, js) for d, lst in data.items() for src, js in lst):
        for cin in ((js.get("Data") or {}).get("Cinemas") or {}).get("Items") or []:
            if not any(k in cgv.fold(cin.get("Name", "")) for k in keys):
                continue
            for vc in cin.get("VersionsCaptions") or []:
                for s in vc.get("ShowTimes") or []:
                    st = s.get("ShowTime", "")
                    if st[:10] != d:
                        continue
                    snap[str(s["Id"])] = {"date": d, "time": st[11:16], "fmt": s.get("ScreenName") or "?",
                                          "seats": f"{s.get('RemainingSeats')}/{s.get('TotalSeats')}",
                                          "url": "https://www.momo.vn" + (s.get("ShowTimeLink") or ""),
                                          "src": src}
    snap = confirm_removals(old, snap, state, "momo_pending_rm", in_scan)
    chains = sorted({c.get("Name", "") for lst in data.values() for _, js in lst
                     for c in (js.get("Data") or {}).get("Cineplexs") or []} - {""})
    if not state.get("momo_open_notified"):
        state["momo_open_notified"] = True
        alerts.append(("ℹ️ MoMo đã mở lịch chiếu Doomsday (" + (", ".join(chains) or "?") + ")",
                       "Trên MoMo, Doomsday đã có suất ở: " + (", ".join(chains) or "?") + ". "
                       + (f"CGV Vạn Hạnh đã có {len(snap)} suất." if snap
                          else "CGV Vạn Hạnh CHƯA có suất — mình vẫn theo dõi tiếp, có là báo ngay."),
                       MOMO_FILM_URL, "normal"))
    new_chains = [c for c in chains if c not in state.get("momo_chains", []) and state.get("momo_chains")]
    if new_chains:
        alerts.append(("ℹ️ MoMo: thêm chuỗi rạp mở bán Doomsday: " + ", ".join(new_chains),
                       "Chuỗi rạp có suất Doomsday trên MoMo hiện gồm: " + ", ".join(chains),
                       MOMO_FILM_URL, "urgent" if any("CGV" in c for c in new_chains) else "normal"))
    state["momo_chains"] = sorted(set(state.get("momo_chains", [])) | set(chains))
    ch = diff(old, snap, today)
    if ch["added"] or ch["removed"]:
        body = describe(ch)
        if ch["added"]:
            seats = "; ".join(f"{ddmm(v['date'])} {v['time']} còn {v['seats']}"
                              for v in sorted(ch["added"].values(), key=lambda v: (v["date"], v["time"]))[:6])
            body += "\n💺 Ghế trống: " + seats
        link = min(ch["added"].values(), key=lambda s: (s["date"], s["time"]))["url"] if ch["added"] \
            else MOMO_FILM_URL
        alerts.append(("🎬 " + title_for("CGV Vạn Hạnh", ch), body, link,
                       "urgent" if ch["added"] else "normal"))
    state["cgvmomo_snap"] = snap
    state["momo_days"] = [d for d in days if d >= today]
    return alerts


# ---------------------------------------------------------------- Galaxy ----
class Galaxy:
    """Mở trang lịch chiếu Galaxy bằng trình duyệt ẩn, đọc dữ liệu suất chiếu trang tự tải về."""

    def __init__(self):
        self.pw = self.browser = None

    def _ensure(self):
        if self.browser and self.browser.is_connected():
            return
        from playwright.sync_api import sync_playwright
        self.pw = self.pw or sync_playwright().start()
        try:
            self.browser = self.pw.chromium.launch(channel="msedge", headless=True)
        except Exception:
            self.browser = self.pw.chromium.launch(headless=True)

    def sessions(self) -> list[dict]:
        self._ensure()
        ctx = self.browser.new_context(locale="vi-VN", timezone_id="Asia/Ho_Chi_Minh")
        try:
            page = ctx.new_page()
            with page.expect_response(lambda r: "/api/v2/mobile/sessions2" in r.url and r.status == 200,
                                      timeout=60000) as info:
                page.goto(GALAXY_PAGE, wait_until="domcontentloaded", timeout=60000)
            return info.value.json()["data"]["result"]
        finally:
            ctx.close()

    def close(self):
        try:
            self.browser and self.browser.close()
            self.pw and self.pw.stop()
        except Exception:
            pass
        self.pw = self.browser = None


def check_galaxy(cfg: dict, state: dict, gx: Galaxy) -> list[tuple]:
    alerts = []
    movie_re = re.compile(cfg["movie_regex"], re.I)
    rows = gx.sessions()
    if len(rows) < 50:
        raise RuntimeError(f"Galaxy trả về quá ít suất ({len(rows)}), bỏ qua lượt này để tránh báo sai")
    doom = [s for s in rows if movie_re.search(f"{s['movie'].get('slug','')} {s['movie'].get('name','')}")]
    if doom and not state.get("galaxy_open"):
        state["galaxy_open"] = True
        cins = sorted({s["cinema"]["name"] for s in doom})
        alerts.append(("🚨 GALAXY ĐÃ MỞ BÁN!",
                       f"Phim đã có {len(doom)} suất ở {len(cins)} rạp: " + ", ".join(cins)[:500],
                       cfg["galaxy_book_url"], "urgent"))
    keys = [cgv.fold(k) for k in cfg["galaxy_cinema_keywords"]]
    snap = {s["id"]: {"date": s["showDate"], "time": s["showTime"], "fmt": s["movieFormat"]}
            for s in doom if any(k in cgv.fold(s["cinema"]["name"]) for k in keys)}
    old = state.get("galaxy_snap", {})
    snap = confirm_removals(old, snap, state, "galaxy_pending_rm")
    ch = diff(old, snap, now_vn().date().isoformat())
    if ch["added"] or ch["removed"]:
        alerts.append(("🎬 " + title_for("Galaxy Sala", ch), describe(ch), cfg["galaxy_book_url"],
                       "urgent" if ch["added"] else "normal"))
    state["galaxy_snap"] = snap
    state["galaxy_total"] = len(rows)
    return alerts


# ------------------------------------------------------------------- main ---
def run_once(cfg, state, gx, which=("CGV", "Galaxy")) -> None:
    checks = {"CGV": lambda: check_cgv(cfg, state), "Galaxy": lambda: check_galaxy(cfg, state, gx),
              "CGVMoveek": lambda: check_cgv_moveek(cfg, state),
              "CGVMoMo": lambda: check_cgv_momo(cfg, state, gx)}
    for name in which:
        try:
            alerts = checks[name]()
            for title, body, url, level in alerts:
                push(cfg, title, body, url, level)
            snap = state.get({"CGV": "cgv_snap", "Galaxy": "galaxy_snap", "CGVMoveek": "cgvmv_snap",
                              "CGVMoMo": "cgvmomo_snap"}[name], {})
            if not alerts:
                extra = {"Galaxy": f", đọc được {state.get('galaxy_total', 0)} suất toàn hệ thống Galaxy",
                         "CGV": f", cổng đặt vé {'ĐÃ MỞ' if state.get('cgv_open') else 'chưa mở'}",
                         "CGVMoveek": f", Moveek có lịch các ngày {', '.join(ddmm(d) for d in state.get('mv_dates', []))}",
                         "CGVMoMo": (f", MoMo có lịch tới {ddmm(state['momo_days'][-1])}"
                                     if state.get("momo_has_schedule") and state.get("momo_days")
                                     else ", MoMo chưa mở mục Lịch chiếu cho Doomsday"),
                         }[name]
                log(f"{name}: không đổi ({len(snap)} suất Doomsday{extra})")
            state.setdefault("errors", {})[name] = 0
            state.setdefault("last_ok", {})[name] = now_vn().isoformat(timespec="seconds")
        except Exception as e:
            n = state.setdefault("errors", {}).get(name, 0) + 1
            state["errors"][name] = n
            log(f"! {name} lỗi lần {n}: {e}")
            if n in (5, 60) or n % 720 == 0:  # lỗi liên tục ~5 phút / ~1 giờ / mỗi 12 giờ -> báo để bạn biết
                push(cfg, f"⚠️ Tracker: {name} đang lỗi", f"Lỗi liên tục {n} lần: {str(e)[:250]}",
                     level="normal")
            if name in ("Galaxy", "CGVMoMo"):
                gx.close()
    if not DRY_RUN:
        STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def heartbeat(cfg, state, which=("CGV", "Galaxy")) -> None:
    """Mỗi sáng 9h gửi 1 tin nhẹ để bạn biết tracker vẫn sống."""
    t = now_vn()
    if t.hour < 9 or state.get("heartbeat") == t.date().isoformat():
        return
    state["heartbeat"] = t.date().isoformat()
    g, c = len(state.get("galaxy_snap", {})), len(state.get("cgv_snap", {}))
    body = f"Galaxy Sala: {g} suất Doomsday."
    if "CGV" in which:
        body += f" CGV Vạn Hạnh: {'đã mở bán, ' + str(c) + ' suất' if state.get('cgv_open') else 'chưa mở bán'}."
    if "CGVMoMo" in which:
        body += (f" CGV Vạn Hạnh (qua MoMo): {len(state.get('cgvmomo_snap', {}))} suất Doomsday."
                 if state.get("momo_has_schedule") else " CGV Vạn Hạnh (qua MoMo): chưa mở bán.")
    if "CGVMoveek" in which:
        body += f" CGV Vạn Hạnh (qua Moveek): {len(state.get('cgvmv_snap', {}))} suất Doomsday."
    push(cfg, "✅ Tracker Doomsday vẫn đang chạy", body, level="low")


def main():
    global DRY_RUN
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--hours", type=float, help="chạy liên tục N giờ rồi thoát")
    ap.add_argument("--test-push", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="chỉ in ra, không gửi, không lưu trạng thái")
    ap.add_argument("--movie", help="regex tên phim (để thử với phim khác)")
    ap.add_argument("--cgv-url", help="URL trang phim CGV (để thử với phim khác)")
    ap.add_argument("--only", nargs="+", choices=["CGV", "Galaxy", "CGVMoveek", "CGVMoMo"])
    args = ap.parse_args()

    cfg = load_config()
    DRY_RUN = args.dry_run
    if args.movie:
        cfg["movie_regex"] = args.movie
    if args.cgv_url:
        cfg["cgv_movie_url"] = args.cgv_url
    state = load_json(STATE_FILE, {}) or {}
    if args.dry_run:
        state = {}

    if args.test_push:
        push(cfg, "Doomsday tracker: test OK", "Nếu bạn thấy thông báo này trên iPhone là đã nối xong.",
             cfg["galaxy_book_url"])
        return

    which = tuple(args.only) if args.only else ("CGV", "Galaxy")
    gx = Galaxy()
    try:
        if args.once:
            run_once(cfg, state, gx, which)
            return
        deadline = time.time() + args.hours * 3600 if args.hours else None
        first = True
        while deadline is None or time.time() < deadline:
            t0 = time.time()
            notice_key = "started_notice:" + ",".join(which)   # báo lại khi đổi nguồn theo dõi
            if first and not state.get(notice_key):
                run_once(cfg, state, gx, which)
                g = state.get("errors", {})
                state[notice_key] = True
                names = {"Galaxy": "Galaxy Sala", "CGV": "CGV Vạn Hạnh", "CGVMoveek": "CGV Vạn Hạnh (qua Moveek)",
                         "CGVMoMo": "CGV Vạn Hạnh (qua MoMo)"}
                push(cfg, "✅ Tracker Doomsday đã bật",
                     "Theo dõi ~1 phút/lần, kể cả khi máy tính tắt:\n" +
                     "\n".join(f"• {names[n]}: {'OK' if not g.get(n) else 'đang lỗi'}" for n in which),
                     level="normal")
                first = False
                time.sleep(max(5, cfg["interval_seconds"] - (time.time() - t0)))
                continue
            first = False
            run_once(cfg, state, gx, which)
            heartbeat(cfg, state, which)
            time.sleep(max(5, cfg["interval_seconds"] - (time.time() - t0)))
    except KeyboardInterrupt:
        log("Đã dừng.")
    except Exception:
        log("! Lỗi nghiêm trọng:\n" + traceback.format_exc())
        raise
    finally:
        gx.close()
        if not DRY_RUN:
            STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
