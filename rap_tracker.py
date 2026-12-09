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
    ch = diff(state.get("galaxy_snap", {}), snap, now_vn().date().isoformat())
    if ch["added"] or ch["removed"]:
        alerts.append(("🎬 " + title_for("Galaxy Sala", ch), describe(ch), cfg["galaxy_book_url"],
                       "urgent" if ch["added"] else "normal"))
    state["galaxy_snap"] = snap
    state["galaxy_total"] = len(rows)
    return alerts


# ------------------------------------------------------------------- main ---
def run_once(cfg, state, gx, which=("CGV", "Galaxy")) -> None:
    checks = {"CGV": lambda: check_cgv(cfg, state), "Galaxy": lambda: check_galaxy(cfg, state, gx)}
    for name in which:
        try:
            alerts = checks[name]()
            for title, body, url, level in alerts:
                push(cfg, title, body, url, level)
            snap = state.get("cgv_snap" if name == "CGV" else "galaxy_snap", {})
            if not alerts:
                extra = (f", đọc được {state.get('galaxy_total', 0)} suất toàn hệ thống Galaxy"
                         if name == "Galaxy" else
                         f", cổng đặt vé {'ĐÃ MỞ' if state.get('cgv_open') else 'chưa mở'}")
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
            if name == "Galaxy":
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
    ap.add_argument("--only", choices=["CGV", "Galaxy"])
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

    which = (args.only,) if args.only else ("CGV", "Galaxy")
    gx = Galaxy()
    try:
        if args.once:
            run_once(cfg, state, gx, which)
            return
        deadline = time.time() + args.hours * 3600 if args.hours else None
        first = True
        while deadline is None or time.time() < deadline:
            t0 = time.time()
            if first and not state.get("started_notice"):
                run_once(cfg, state, gx, which)
                g = state.get("errors", {})
                state["started_notice"] = True
                push(cfg, "✅ Tracker Doomsday đã bật trên cloud",
                     "Theo dõi Galaxy Sala + CGV Vạn Hạnh ~1 phút/lần, kể cả khi máy tính tắt.\n"
                     f"Galaxy: {'OK' if not g.get('Galaxy') else 'đang lỗi'} · "
                     f"CGV: {'OK' if not g.get('CGV') else 'đang lỗi'}", level="normal")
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
