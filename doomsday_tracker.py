#!/usr/bin/env python3
"""
Theo dõi lịch chiếu AVENGERS: DOOMSDAY (Ngày Tận Thế) tại CGV Việt Nam,
ưu tiên phòng chiếu xịn nhất (IMAX > ULTRA 4DX > INFINITY VISION > 4DX > SCREENX ...).

- Chỉ dùng thư viện chuẩn Python, không cần cài thêm gì.
- Khi có suất MỚI ở phòng premium -> bật thông báo Windows (+ Telegram nếu cấu hình).
- Lưu trạng thái vào seen_showtimes.json nên chỉ báo những suất chưa từng thấy.

Cách dùng:
    python doomsday_tracker.py                  # quét 1 lần
    python doomsday_tracker.py --watch 10       # quét lặp lại mỗi 10 phút
    python doomsday_tracker.py --city "Hồ Chí Minh" --formats IMAX "ULTRA 4DX"
    python doomsday_tracker.py --test-notify    # thử thông báo

Telegram (tuỳ chọn): đặt biến môi trường TELEGRAM_BOT_TOKEN và TELEGRAM_CHAT_ID.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass, asdict
from html.parser import HTMLParser
from pathlib import Path

# ----------------------------------------------------------------- cấu hình --
BASE = "https://www.cgv.vn/default"
MOVIE_URLS = [f"{BASE}/avengers-doomsday.html"]
# Bắt cả các bản suất chiếu sớm / sneak show CGV có thể tạo thành phim riêng.
TITLE_REGEX = r"AVENGERS.*(DOOMSDAY|NG[ÀA]Y T[ẬA]N TH[ẾE])"
LISTING_URLS = [f"{BASE}/movies/now-showing.html", f"{BASE}/movies/coming-soon-1.html"]
SCHEDULE_URL = f"{BASE}/cinemas/product/ajaxschedule/"

RELEASE_DATE = dt.date(2026, 12, 18)
SCAN_FROM = RELEASE_DATE - dt.timedelta(days=3)   # bắt cả suất chiếu sớm
SCAN_DAYS = 21

# Thứ hạng phòng chiếu: đứng trước = xịn hơn. Khoá so khớp đã bỏ dấu cách/gạch.
FORMAT_RANK = [
    ("IMAX", "IMAX"),
    ("ULTRA 4DX", "ULTRA4DX"),          # 4DX + ScreenX, chỉ có ở CGV Vạn Hạnh Mall
    ("INFINITY VISION", "INFINITYVISION"),  # chuẩn màn hình >= 45 feet của CGV
    ("4DX", "4DX"),
    ("SCREENX", "SCREENX"),
    ("GOLD CLASS", "GOLDCLASS"),
    ("L'AMOUR", "LAMOUR"),
    ("STARIUM", "STARIUM"),
]
DEFAULT_ALERT_FORMATS = ["IMAX", "ULTRA 4DX", "INFINITY VISION", "4DX", "SCREENX"]

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "seen_showtimes.json"
REPORT_FILE = HERE / "doomsday_showtimes.md"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


def fold(text: str) -> str:
    """Bỏ dấu + chữ thường: 'Hồ Chí Minh' == 'ho chi minh' (CGV ghi lẫn lộn)."""
    text = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in text if unicodedata.category(c) != "Mn").lower().strip()


# ------------------------------------------------------------------- HTTP --
class BlockedError(RuntimeError):
    pass


def is_blocked(text: str) -> bool:
    """Trang chặn thật của CGV không có <title>; trang thường cũng nhúng script TSPD nên không dựa vào đó."""
    if "testing whether you are a human" in text[:20000]:
        return True
    head = text[:4000]
    return ("TSPD" in head or "bobcmn" in head) and "<title" not in text[:20000].lower()


def http(url: str, data: dict | None = None, timeout: int = 20) -> str:
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(url, data=body, headers={
        "User-Agent": UA,
        "X-Requested-With": "XMLHttpRequest",
        "Accept-Language": "vi-VN,vi;q=0.9",
    })
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                text = r.read().decode("utf-8", errors="replace")
            if "cgv.vn" in url and is_blocked(text):
                raise BlockedError("CGV đang hiện trang chống bot/CAPTCHA — không đọc được lịch")
            return text
        except BlockedError:
            raise  # bị chặn thì không thử dồn dập thêm
        except Exception as e:  # mạng chập chờn -> thử lại
            if attempt == 2:
                raise
            print(f"  ! lỗi mạng ({e}), thử lại...", file=sys.stderr)
            time.sleep(3 * (attempt + 1))
    return ""


# --------------------------------------------------- tìm mã phim (booking) --
def find_movie_codes(extra_urls: list[str], title_re: str, scan_listings: bool = True) -> dict[str, str]:
    """Trả về {movie_code: title}. Mã chỉ xuất hiện khi CGV đã mở nút 'Mua vé'.
    Nếu bị chặn bot -> ném BlockedError (KHÔNG được hiểu nhầm thành 'chưa mở bán')."""
    pattern = re.compile(title_re, re.I)
    urls = list(dict.fromkeys(MOVIE_URLS + extra_urls))
    # Quét danh sách phim để bắt các trang phụ (suất chiếu sớm, bản lồng tiếng...)
    for lst in (LISTING_URLS if scan_listings else []):
        try:
            page = http(lst)
        except BlockedError:
            raise
        except Exception as e:
            print(f"  ! không đọc được {lst}: {e}", file=sys.stderr)
            continue
        for href, title in re.findall(r'href="([^"]+\.html)"[^>]*title="([^"]*)"', page):
            if pattern.search(html.unescape(title)) and href not in urls:
                urls.append(href)

    codes: dict[str, str] = {}
    for u in urls:
        page = http(u)  # lỗi trang phim chính phải nổi lên, không được nuốt
        m = re.search(r'var productname = "\d+_([^"]*)"', page)
        title = html.unescape(m.group(1)) if m else u
        for code in re.findall(r"Quickbooking\('(\d+)'\)", page):
            codes[code] = title
    return codes


# --------------------------------------------------- parse HTML lịch chiếu --
@dataclass
class Showtime:
    date: str
    city: str
    fmt: str        # vd "IMAX2D Phụ Đề Việt"
    site: str       # vd "CGV Vincom Center Landmark 81"
    hall: str       # vd "Rạp IMAX"
    time: str
    url: str
    movie: str = ""
    rank_name: str = ""
    rank: int = 999

    @property
    def key(self) -> str:
        m = re.search(r"/seq/(\d+)", self.url)
        return m.group(1) if m else f"{self.date}|{self.site}|{self.hall}|{self.time}"


class ScheduleParser(HTMLParser):
    """Cấu trúc CGV: dt>span(thành phố) > dt>span(định dạng) > h3(rạp) > h4(phòng) > a>span(giờ)."""

    def __init__(self, date: str):
        super().__init__()
        self.date = date
        self.city = self.fmt = self.site = self.hall = ""
        self.depth_type = 0          # đang ở bên trong khối định dạng hay chưa
        self.in_dt = self.in_h3 = self.in_h4 = self.in_time = False
        self.href = ""
        self.buf = ""
        self.results: list[Showtime] = []
        self._div_stack: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class", "") or ""
        if tag == "div":
            self._div_stack.append(cls)
        if tag == "dt":
            self.in_dt, self.buf = True, ""
        elif tag == "h3":
            self.in_h3, self.buf = True, ""
        elif tag == "h4":
            self.in_h4, self.buf = True, ""
        elif tag == "a" and "/booking/" in (a.get("href") or ""):
            self.href = a["href"]
        elif tag == "span" and self.href:
            self.in_time, self.buf = True, ""

    def handle_endtag(self, tag):
        text = re.sub(r"\s+", " ", self.buf).strip()
        if tag == "dt" and self.in_dt:
            self.in_dt = False
            # dt nằm trong khối "tabs-cgv-movie-type" là định dạng, còn lại là thành phố
            if any("tabs-cgv-movie-type" in c for c in self._div_stack):
                self.fmt = text
            else:
                self.city, self.fmt = text, ""
        elif tag == "h3" and self.in_h3:
            self.in_h3, self.site = False, text
        elif tag == "h4" and self.in_h4:
            self.in_h4, self.hall = False, text
        elif tag == "span" and self.in_time:
            self.in_time = False
            self.results.append(Showtime(self.date, self.city, self.fmt, self.site,
                                         self.hall, text, self.href))
        elif tag == "a":
            self.href = ""
        elif tag == "div" and self._div_stack:
            self._div_stack.pop()

    def handle_data(self, data):
        if self.in_dt or self.in_h3 or self.in_h4 or self.in_time:
            self.buf += data


def classify(s: Showtime) -> None:
    norm = re.sub(r"[\s\-'_]", "", f"{s.fmt} {s.hall}".upper())
    for i, (name, key) in enumerate(FORMAT_RANK):
        if key in norm:
            s.rank_name, s.rank = name, i
            return
    s.rank_name, s.rank = "Thường", 999


def fetch_schedule(code: str, day: dt.date) -> list[Showtime]:
    raw = http(SCHEDULE_URL, {"id": code, "dy": day.strftime("%Y%m%d")})
    if "note-msg" in raw and "/booking/" not in raw:
        return []
    p = ScheduleParser(day.isoformat())
    p.feed(raw)
    for s in p.results:
        classify(s)
    return p.results


# -------------------------------------------------------------- thông báo --
def notify_windows(title: str, body: str) -> None:
    if os.name != "nt":
        return
    ps = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$t = $x.GetElementsByTagName('text')
$t.Item(0).AppendChild($x.CreateTextNode($env:TOAST_TITLE)) > $null
$t.Item(1).AppendChild($x.CreateTextNode($env:TOAST_BODY)) > $null
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""
    env = dict(os.environ, TOAST_TITLE=title, TOAST_BODY=body[:250])
    try:
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
                       env=env, timeout=30, capture_output=True)
    except Exception as e:
        print(f"  ! không bật được thông báo Windows: {e}", file=sys.stderr)
    try:
        import winsound
        for _ in range(3):
            winsound.Beep(1200, 250)
    except Exception:
        pass


def notify_telegram(text: str) -> None:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return
    try:
        http(f"https://api.telegram.org/bot{token}/sendMessage",
             {"chat_id": chat, "text": text[:4000], "disable_web_page_preview": "true"})
    except Exception as e:
        print(f"  ! gửi Telegram lỗi: {e}", file=sys.stderr)


def notify(title: str, body: str, full: str) -> None:
    notify_windows(title, body)
    notify_telegram(f"{title}\n\n{full}")


# ---------------------------------------------------------------- báo cáo --
def fmt_line(s: Showtime) -> str:
    return f"{s.date} {s.time}  [{s.rank_name}] {s.site} – {s.hall} ({s.fmt})  {s.url}"


def write_report(shows: list[Showtime], codes: dict[str, str]) -> None:
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [f"# Lịch chiếu Avengers: Doomsday – CGV (cập nhật {now})", ""]
    if not codes:
        lines.append("_CGV chưa mở bán (trang phim chưa có nút Mua vé)._")
    by_rank: dict[str, list[Showtime]] = {}
    for s in sorted(shows, key=lambda s: (s.rank, s.date, s.time, s.site)):
        by_rank.setdefault(s.rank_name, []).append(s)
    for name, items in by_rank.items():
        lines += ["", f"## {name} ({len(items)} suất)", "",
                  "| Ngày | Giờ | Thành phố | Rạp | Phòng | Định dạng | Đặt vé |",
                  "|---|---|---|---|---|---|---|"]
        lines += [f"| {s.date} | {s.time} | {s.city} | {s.site} | {s.hall} | {s.fmt} | [link]({s.url}) |"
                  for s in items]
    REPORT_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


# -------------------------------------------------------------------- run --
def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"seen": {}, "booking_open": False}


def scan_once(args) -> int:
    state = load_state()
    print(f"\n[{dt.datetime.now():%H:%M:%S}] Đang kiểm tra CGV...")
    codes = find_movie_codes(args.url, args.title_regex)
    if args.code:
        codes.update({c: "(mã nhập tay)" for c in args.code})

    if not codes:
        print("  -> Chưa mở bán: trang phim chưa có nút 'Mua vé'.")
        write_report([], codes)
        return 0

    if not state.get("booking_open"):
        state["booking_open"] = True
        print("  ★ CGV ĐÃ MỞ NÚT MUA VÉ!")
        notify("CGV đã mở bán Avengers: Doomsday!",
               "Đang quét suất IMAX/premium...", f"Mã phim: {', '.join(codes)}")

    alert_keys = {re.sub(r"[\s\-'_]", "", f.upper()) for f in args.formats}
    start = max(dt.date.today(), args.start)
    days = [start + dt.timedelta(days=i) for i in range(args.days)]
    all_shows: list[Showtime] = []
    for code, title in codes.items():
        for d in days:
            try:
                shows = fetch_schedule(code, d)
            except Exception as e:
                print(f"  ! lỗi lấy lịch {code} ngày {d}: {e}", file=sys.stderr)
                continue
            for s in shows:
                s.movie = title
            all_shows += shows
            time.sleep(args.delay)

    if args.city:
        cities = [fold(c) for c in args.city]
        all_shows = [s for s in all_shows if fold(s.city) in cities]
    if args.site:
        all_shows = [s for s in all_shows
                     if any(fold(k) in fold(s.site) for k in args.site)]

    premium = [s for s in all_shows
               if re.sub(r"[\s\-'_]", "", s.rank_name.upper()) in alert_keys]
    premium.sort(key=lambda s: (s.rank, s.date, s.time, s.site))
    new = [s for s in premium if s.key not in state["seen"]]

    print(f"  Tổng {len(all_shows)} suất, {len(premium)} suất premium, {len(new)} suất mới.")
    for s in premium[: args.show]:
        print(("  NEW " if s in new else "      ") + fmt_line(s))

    if new:
        best = new[0]
        summary = {}
        for s in new:
            summary[s.rank_name] = summary.get(s.rank_name, 0) + 1
        body = ", ".join(f"{k}: {v}" for k, v in summary.items())
        notify(f"Doomsday: {len(new)} suất mới ({best.rank_name})",
               f"{body}. Sớm nhất: {best.date} {best.time} {best.site}",
               "\n".join(fmt_line(s) for s in new[:40]))
        for s in new:
            state["seen"][s.key] = asdict(s) | {"first_seen": dt.datetime.now().isoformat()}

    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    write_report(all_shows, codes)
    print(f"  Báo cáo đầy đủ: {REPORT_FILE.name}")
    return len(new)


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="Theo dõi suất chiếu Avengers: Doomsday ở CGV")
    ap.add_argument("--watch", type=float, metavar="PHÚT",
                    help="quét lặp lại mỗi N phút (mặc định: chỉ quét 1 lần)")
    ap.add_argument("--formats", nargs="+", default=DEFAULT_ALERT_FORMATS,
                    help="loại phòng cần báo, vd: IMAX \"ULTRA 4DX\" \"INFINITY VISION\" 4DX SCREENX")
    ap.add_argument("--city", nargs="+", help='lọc thành phố, vd: "Hồ Chí Minh" "Hà Nội"')
    ap.add_argument("--site", nargs="+", help='lọc rạp theo tên chứa chuỗi, vd: "Landmark" "Vivo"')
    ap.add_argument("--start", type=dt.date.fromisoformat, default=SCAN_FROM,
                    help="ngày bắt đầu quét (YYYY-MM-DD)")
    ap.add_argument("--days", type=int, default=SCAN_DAYS, help="số ngày quét")
    ap.add_argument("--url", nargs="+", default=[], help="thêm URL trang phim CGV để theo dõi")
    ap.add_argument("--title-regex", default=TITLE_REGEX)
    ap.add_argument("--code", nargs="+", help="mã phim Quickbooking nhập tay (để thử)")
    ap.add_argument("--delay", type=float, default=0.4, help="giãn cách giữa các request (giây)")
    ap.add_argument("--show", type=int, default=30, help="số suất premium in ra màn hình")
    ap.add_argument("--test-notify", action="store_true", help="chỉ thử thông báo rồi thoát")
    args = ap.parse_args()

    if args.test_notify:
        notify("Doomsday tracker", "Thông báo đang hoạt động!", "Test từ doomsday_tracker.py")
        print("Đã gửi thông báo thử.")
        return

    if not args.watch:
        scan_once(args)
        return
    print(f"Chế độ theo dõi: quét mỗi {args.watch:g} phút. Ctrl+C để dừng.")
    while True:
        try:
            scan_once(args)
        except KeyboardInterrupt:
            raise
        except Exception as e:
            print(f"  ! lỗi: {e}", file=sys.stderr)
        time.sleep(args.watch * 60)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nĐã dừng.")
