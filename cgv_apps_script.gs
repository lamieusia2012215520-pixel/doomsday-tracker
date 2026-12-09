/**
 * Google Apps Script — theo dõi Avengers: Doomsday tại CGV Vạn Hạnh Mall, chạy trên cloud mỗi 1 phút.
 * Push về iPhone qua app ntfy (và Bark nếu có).
 *
 * CÀI ĐẶT:
 *  1. Vào https://script.google.com -> New project -> dán toàn bộ file này vào Code.gs
 *  2. Sửa NTFY_TOPIC bên dưới cho TRÙNG với topic trong rap_config.json (topic bạn đã đăng ký trong app ntfy)
 *  3. Chọn hàm `setup` -> Run (cấp quyền lần đầu). Nó gửi 1 push thử và tạo lịch chạy mỗi phút.
 *  Gỡ: chạy hàm `teardown`.
 */
const NTFY_TOPIC = 'DAN_TOPIC_CUA_BAN_VAO_DAY';
const NTFY_SERVER = 'https://ntfy.sh';
const BARK_KEY = '';                       // tuỳ chọn
const SITE_KEYWORDS = ['van hanh'];        // so khớp không dấu với tên rạp CGV
const MOVIE_URL = 'https://www.cgv.vn/default/avengers-doomsday.html';
const LISTING_URLS = ['https://www.cgv.vn/default/movies/now-showing.html',
                      'https://www.cgv.vn/default/movies/coming-soon-1.html'];
const TITLE_RE = /AVENGERS.*(DOOMSDAY|NG[ÀA]Y T[ẬA]N TH[ẾE])/i;
const SCHEDULE_URL = 'https://www.cgv.vn/default/cinemas/product/ajaxschedule/';
const SCAN_FROM = '2026-12-15';
const SCAN_DAYS = 21;
const RANK = [['IMAX', 'IMAX'], ['ULTRA4DX', 'ULTRA 4DX'], ['INFINITYVISION', 'INFINITY VISION'],
              ['4DX', '4DX'], ['SCREENX', 'SCREENX'], ['GOLDCLASS', 'GOLD CLASS'], ['LAMOUR', "L'AMOUR"]];
const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36';

function setup() {
  teardown();
  ScriptApp.newTrigger('checkCGV').timeBased().everyMinutes(1).create();
  push_('Apps Script: test OK', 'Đã bật theo dõi CGV Vạn Hạnh mỗi phút (chạy trên cloud).', MOVIE_URL, false);
  checkCGV();
}

function teardown() {
  ScriptApp.getProjectTriggers().forEach(t => ScriptApp.deleteTrigger(t));
}

function checkCGV() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) return;  // lần trước chưa chạy xong
  try {
    const props = PropertiesService.getScriptProperties();
    const seen = JSON.parse(props.getProperty('seen') || '{}');
    const codes = findCodes_();
    if (!codes.length) { console.log('CGV chưa mở bán'); props.setProperty('errors', '0'); return; }

    if (props.getProperty('open') !== '1') {
      props.setProperty('open', '1');
      push_('CGV ĐÃ MỞ BÁN Doomsday!', 'CGV vừa mở nút Mua vé. Đang dò suất ở Vạn Hạnh Mall...', MOVIE_URL, true);
    }
    const today = Utilities.formatDate(new Date(), 'Asia/Ho_Chi_Minh', 'yyyy-MM-dd');
    const start = new Date((today > SCAN_FROM ? today : SCAN_FROM) + 'T00:00:00Z');
    const reqs = [];
    codes.forEach(code => {
      for (let i = 0; i < SCAN_DAYS; i++) {
        const d = new Date(start.getTime() + i * 86400000);
        const dy = Utilities.formatDate(d, 'UTC', 'yyyyMMdd');
        reqs.push({ url: SCHEDULE_URL, method: 'post', payload: { id: code, dy: dy },
                    headers: { 'User-Agent': UA, 'X-Requested-With': 'XMLHttpRequest' },
                    muteHttpExceptions: true, dy: dy });
      }
    });
    const resps = UrlFetchApp.fetchAll(reqs.map(r => { const c = Object.assign({}, r); delete c.dy; return c; }));
    const fresh = [];
    resps.forEach((r, i) => {
      if (r.getResponseCode() !== 200) return;
      parseSchedule_(r.getContentText(), reqs[i].dy).forEach(s => {
        if (SITE_KEYWORDS.some(k => fold_(s.site).indexOf(k) >= 0) && !seen[s.key]) {
          seen[s.key] = 1; fresh.push(s);
        }
      });
    });
    if (fresh.length) {
      fresh.sort((a, b) => a.rank - b.rank || (a.date + a.time).localeCompare(b.date + b.time));
      const lines = fresh.slice(0, 25).map(s => `${s.date.slice(6)}/${s.date.slice(4, 6)} ${s.time} · ${s.rankName} · ${s.hall}`);
      push_(`CGV Vạn Hạnh: ${fresh.length} suất Doomsday mới (${fresh[0].rankName})`, lines.join('\n'), fresh[0].url, true);
    }
    props.setProperty('seen', JSON.stringify(seen));
    props.setProperty('errors', '0');
  } catch (e) {
    const props = PropertiesService.getScriptProperties();
    const n = Number(props.getProperty('errors') || 0) + 1;
    props.setProperty('errors', String(n));
    console.error(e);
    if (n === 10) push_('Apps Script: CGV lỗi liên tục', String(e).slice(0, 300), '', false);
  } finally {
    lock.releaseLock();
  }
}

function findCodes_() {
  const urls = [MOVIE_URL];
  LISTING_URLS.forEach(u => {
    const html = get_(u);
    const re = /href="([^"]+\.html)"[^>]*title="([^"]*)"/g; let m;
    while ((m = re.exec(html))) if (TITLE_RE.test(m[2]) && urls.indexOf(m[1]) < 0) urls.push(m[1]);
  });
  const codes = [];
  urls.forEach(u => {
    const re = /Quickbooking\('(\d+)'\)/g; let m; const html = get_(u);
    while ((m = re.exec(html))) if (codes.indexOf(m[1]) < 0) codes.push(m[1]);
  });
  return codes;
}

/** Quét tuần tự: dt>span (thành phố/định dạng) -> h3 (rạp) -> h4 (phòng) -> link đặt vé + giờ. */
function parseSchedule_(html, dy) {
  const out = []; let fmt = '', site = '', hall = '';
  const re = /<dt[^>]*>\s*<span>([^<]*)<\/span>|<h3>([^<]*)<\/h3>|<h4>([^<]*)<\/h4>|<a href="([^"]*\/booking\/[^"]*)"[^>]*>\s*<span>([^<]*)<\/span>/g;
  let m;
  while ((m = re.exec(html))) {
    if (m[1] !== undefined) fmt = m[1].trim();
    else if (m[2] !== undefined) site = m[2].trim();
    else if (m[3] !== undefined) hall = m[3].trim();
    else {
      const norm = (fmt + ' ' + hall).toUpperCase().replace(/[\s\-'_]/g, '');
      let rank = 99, rankName = 'Thường';
      for (let i = 0; i < RANK.length; i++) if (norm.indexOf(RANK[i][0]) >= 0) { rank = i; rankName = RANK[i][1]; break; }
      const seq = (m[4].match(/\/seq\/(\d+)/) || [])[1];
      out.push({ date: dy, time: m[5].trim(), fmt: fmt, site: site, hall: hall, url: m[4],
                 key: seq || [dy, site, hall, m[5]].join('|'), rank: rank, rankName: rankName });
    }
  }
  return out;
}

function get_(url) {
  const r = UrlFetchApp.fetch(url, { headers: { 'User-Agent': UA }, muteHttpExceptions: true });
  if (r.getResponseCode() !== 200) throw new Error(`HTTP ${r.getResponseCode()} ${url}`);
  return r.getContentText();
}

function fold_(s) {
  return s.replace(/đ/g, 'd').replace(/Đ/g, 'D').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
}

function push_(title, body, url, urgent) {
  const payload = { topic: NTFY_TOPIC, title: title, message: body, priority: urgent ? 5 : 3,
                    tags: [urgent ? 'rotating_light' : 'movie_camera'] };
  if (url) payload.click = url;
  UrlFetchApp.fetch(NTFY_SERVER, { method: 'post', contentType: 'application/json',
                                   payload: JSON.stringify(payload), muteHttpExceptions: true });
  if (BARK_KEY) {
    const b = { device_key: BARK_KEY, title: title, body: body.slice(0, 1000),
                level: urgent ? 'critical' : 'active', volume: 10, group: 'doomsday' };
    if (url) b.url = url;
    UrlFetchApp.fetch('https://api.day.app/push', { method: 'post', contentType: 'application/json',
                                                    payload: JSON.stringify(b), muteHttpExceptions: true });
  }
}
