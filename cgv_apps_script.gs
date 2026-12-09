/**
 * Google Apps Script — săn vé Avengers: Doomsday tại CGV Vạn Hạnh Mall. Chạy trên cloud Google mỗi 1 phút.
 * Báo về iPhone (app ntfy) khi: CGV mở cổng đặt vé, mở ngày mới, định dạng mới, thêm suất, huỷ/đổi suất.
 *
 * Cài: dán file này vào script.google.com, sửa NTFY_TOPIC, chạy hàm `setup` một lần. Gỡ: chạy `teardown`.
 * Giới hạn Google: ~20.000 lượt tải/ngày -> cổng bán vé kiểm tra MỖI PHÚT, lịch từng ngày xoay vòng ~2 phút/lần.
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
const WATCH_UNTIL_AT_LEAST = '2026-12-24'; // luôn quét tới ít nhất ngày này
const DAYS_PER_RUN = 8;
const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36';

function setup() {
  teardown();
  ScriptApp.newTrigger('checkCGV').timeBased().everyMinutes(1).create();
  push_('✅ Google Apps Script đã bật', 'Đang theo dõi CGV Vạn Hạnh mỗi phút (chạy trên cloud Google).', MOVIE_URL, 'normal');
  checkCGV();
}

/** Thử nhanh: máy chủ Google có vào được CGV không (xem kết quả ở Execution log). */
function testCGV() {
  const t0 = Date.now();
  try {
    const r = UrlFetchApp.fetch(MOVIE_URL, { headers: { 'User-Agent': UA }, muteHttpExceptions: true });
    const t = r.getContentText();
    console.log('KET QUA: HTTP ' + r.getResponseCode() + ' | dai ' + t.length + ' | bi chan: ' + blocked_(t) +
                ' | co trang phim: ' + (t.indexOf('var productname') >= 0) + ' | ' + (Date.now() - t0) + 'ms');
  } catch (e) {
    console.log('KET QUA: LOI ' + String(e) + ' | ' + (Date.now() - t0) + 'ms');
  }
}

function teardown() {
  ScriptApp.getProjectTriggers().forEach(t => ScriptApp.deleteTrigger(t));
}

/** Xoá trí nhớ (dùng khi muốn bắt đầu lại từ đầu). */
function resetState() {
  PropertiesService.getScriptProperties().deleteAllProperties();
}

function checkCGV() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) return;
  const props = PropertiesService.getScriptProperties();
  try {
    const run = Number(props.getProperty('run') || 0) + 1;
    props.setProperty('run', String(run));
    const codes = findCodes_(props.getProperty('open') === '1' || run % 10 === 1);
    if (!codes.length) { props.setProperty('errors', '0'); console.log('CGV chưa mở bán'); return; }

    if (props.getProperty('open') !== '1') {
      props.setProperty('open', '1');
      push_('🚨 CGV ĐÃ MỞ CỔNG ĐẶT VÉ!', 'CGV vừa mở bán Avengers: Doomsday. Vào đặt ngay!', MOVIE_URL, 'urgent');
    }

    // Danh sách ngày cần quét: hôm nay -> max(24/12, ngày có suất xa nhất + 3), tối đa 30 ngày
    const today = vnDate_(0);
    const lastKnown = props.getProperty('lastDate') || today;
    let end = [WATCH_UNTIL_AT_LEAST, addDays_(lastKnown, 3)].sort()[1];
    if (end > addDays_(today, 30)) end = addDays_(today, 30);
    const days = [];
    for (let d = today; d <= end; d = addDays_(d, 1)) days.push(d);
    const groups = Math.ceil(days.length / DAYS_PER_RUN);
    const g = run % groups;
    const batch = days.slice(g * DAYS_PER_RUN, (g + 1) * DAYS_PER_RUN);

    const reqs = [];
    codes.forEach(code => batch.forEach(d => reqs.push({
      url: SCHEDULE_URL, method: 'post', payload: { id: code, dy: d.replace(/-/g, '') },
      headers: { 'User-Agent': UA, 'X-Requested-With': 'XMLHttpRequest' }, muteHttpExceptions: true })));
    const resps = UrlFetchApp.fetchAll(reqs);

    const fresh = {};      // date -> {key: {t,f,u}}
    let i = 0;
    codes.forEach(() => batch.forEach(d => {
      const r = resps[i++];
      if (r.getResponseCode() !== 200) throw new Error('CGV HTTP ' + r.getResponseCode());
      if (blocked_(r.getContentText())) throw new Error('CGV đang hiện trang chống bot/CAPTCHA');
      fresh[d] = fresh[d] || {};
      parseSchedule_(r.getContentText()).forEach(s => {
        if (SITE_KEYWORDS.some(k => fold_(s.site).indexOf(k) >= 0)) fresh[d][s.key] = { t: s.time, f: s.fmt, u: s.url };
      });
    }));

    const known = JSON.parse(props.getProperty('knownDates') || '[]');
    const ch = { added: [], removed: [], newDates: [], newFmts: [] };
    let link = '';
    batch.forEach(d => {
      const old = JSON.parse(props.getProperty('snap_' + d) || '{}');
      const now = fresh[d];
      const oldFmts = {}; Object.values(old).forEach(v => oldFmts[v.f] = 1);
      Object.keys(now).forEach(k => {
        if (!old[k]) { ch.added.push({ d: d, t: now[k].t, f: now[k].f }); link = link || now[k].u; }
      });
      if (d > today) Object.keys(old).forEach(k => { if (!now[k]) ch.removed.push({ d: d, t: old[k].t, f: old[k].f }); });
      if (Object.keys(now).length && known.indexOf(d) < 0) { ch.newDates.push(d); known.push(d); }
      const nf = {}; Object.values(now).forEach(v => { if (!oldFmts[v.f]) nf[v.f] = 1; });
      if (Object.keys(old).length) Object.keys(nf).forEach(f => ch.newFmts.push(d + '|' + f));
      const slim = {}; Object.keys(now).forEach(k => slim[k] = { t: now[k].t, f: now[k].f });
      props.setProperty('snap_' + d, JSON.stringify(slim));
      if (Object.keys(now).length && d > (props.getProperty('lastDate') || '')) props.setProperty('lastDate', d);
    });
    props.setProperty('knownDates', JSON.stringify(known.filter(d => d >= today)));

    if (ch.added.length || ch.removed.length) {
      push_('🎬 ' + title_(ch), describe_(ch), link || MOVIE_URL, ch.added.length ? 'urgent' : 'normal');
    }
    props.setProperty('errors', '0');
  } catch (e) {
    const n = Number(props.getProperty('errors') || 0) + 1;
    props.setProperty('errors', String(n));
    console.error(e);
    if (n === 5 || n === 60 || n % 720 === 0) push_('⚠️ Apps Script: CGV đang lỗi', 'Lỗi liên tục ' + n + ' lần: ' + String(e).slice(0, 250), '', 'normal');
  } finally {
    lock.releaseLock();
  }
}

function title_(ch) {
  const p = [];
  if (ch.newDates.length) p.push('mở ngày ' + ch.newDates.map(ddmm_).join(', '));
  else if (ch.newFmts.length) p.push('định dạng mới');
  if (ch.added.length) p.push('+' + ch.added.length + ' suất');
  if (ch.removed.length) p.push('-' + ch.removed.length + ' suất');
  return 'CGV Vạn Hạnh: ' + p.join(', ');
}

function describe_(ch) {
  const L = [];
  if (ch.newDates.length) L.push('📅 NGÀY MỚI MỞ: ' + ch.newDates.map(ddmm_).join(', '));
  const nf = ch.newFmts.filter(x => ch.newDates.indexOf(x.split('|')[0]) < 0)
                       .map(x => ddmm_(x.split('|')[0]) + ' ' + x.split('|')[1]);
  if (nf.length) L.push('🆕 ĐỊNH DẠNG MỚI: ' + nf.join('; '));
  const grp = (arr) => { const m = {}; arr.forEach(s => { const k = s.d + '|' + s.f; (m[k] = m[k] || []).push(s.t); });
    return Object.keys(m).sort().map(k => '• ' + ddmm_(k.split('|')[0]) + ' ' + k.split('|')[1] + ': ' + m[k].sort().join(', ')); };
  if (ch.added.length) { L.push('➕ ' + ch.added.length + ' suất mới:'); L.push.apply(L, grp(ch.added)); }
  if (ch.removed.length) { L.push('➖ ' + ch.removed.length + ' suất bị huỷ/đổi:'); L.push.apply(L, grp(ch.removed)); }
  return L.join('\n');
}

function findCodes_(scanListings) {
  const urls = [MOVIE_URL];
  if (scanListings) LISTING_URLS.forEach(u => {
    const html = get_(u); const re = /href="([^"]+\.html)"[^>]*title="([^"]*)"/g; let m;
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
function parseSchedule_(html) {
  const out = []; let fmt = '', site = '', hall = '';
  const re = /<dt[^>]*>\s*<span>([^<]*)<\/span>|<h3>([^<]*)<\/h3>|<h4>([^<]*)<\/h4>|<a href="([^"]*\/booking\/[^"]*)"[^>]*>\s*<span>([^<]*)<\/span>/g;
  let m;
  while ((m = re.exec(html))) {
    if (m[1] !== undefined) fmt = m[1].trim();
    else if (m[2] !== undefined) site = m[2].trim();
    else if (m[3] !== undefined) hall = m[3].trim();
    else {
      const seq = (m[4].match(/\/seq\/(\d+)/) || [])[1];
      out.push({ time: m[5].trim(), fmt: fmt || hall, site: site, url: m[4], key: seq || [site, hall, m[5]].join('|') });
    }
  }
  return out;
}

function get_(url) {
  const r = UrlFetchApp.fetch(url, { headers: { 'User-Agent': UA }, muteHttpExceptions: true });
  if (r.getResponseCode() !== 200) throw new Error('HTTP ' + r.getResponseCode() + ' ' + url);
  const t = r.getContentText();
  if (blocked_(t)) throw new Error('CGV đang hiện trang chống bot/CAPTCHA');
  return t;
}

function blocked_(t) {
  // Trang chặn thật không có <title>; trang thường cũng nhúng script TSPD nên không dựa vào đó.
  if (t.slice(0, 20000).indexOf('testing whether you are a human') >= 0) return true;
  const h = t.slice(0, 4000);
  return (h.indexOf('TSPD') >= 0 || h.indexOf('bobcmn') >= 0) && t.slice(0, 20000).toLowerCase().indexOf('<title') < 0;
}

function vnDate_(plus) {
  return Utilities.formatDate(new Date(Date.now() + plus * 86400000), 'Asia/Ho_Chi_Minh', 'yyyy-MM-dd');
}
function addDays_(d, n) {
  return Utilities.formatDate(new Date(new Date(d + 'T12:00:00Z').getTime() + n * 86400000), 'UTC', 'yyyy-MM-dd');
}
function ddmm_(d) { return d.slice(8, 10) + '/' + d.slice(5, 7); }

function fold_(s) {
  return s.replace(/đ/g, 'd').replace(/Đ/g, 'D').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
}

function push_(title, body, url, level) {
  const payload = { topic: NTFY_TOPIC, title: title, message: body.slice(0, 3800),
                    priority: level === 'urgent' ? 5 : 3, tags: [level === 'urgent' ? 'rotating_light' : 'movie_camera'] };
  if (url) payload.click = url;
  UrlFetchApp.fetch(NTFY_SERVER, { method: 'post', contentType: 'application/json',
                                   payload: JSON.stringify(payload), muteHttpExceptions: true });
  if (BARK_KEY) {
    const b = { device_key: BARK_KEY, title: title, body: body.slice(0, 1000),
                level: level === 'urgent' ? 'critical' : 'active', volume: 10, group: 'doomsday' };
    if (url) b.url = url;
    UrlFetchApp.fetch('https://api.day.app/push', { method: 'post', contentType: 'application/json',
                                                    payload: JSON.stringify(b), muteHttpExceptions: true });
  }
}
