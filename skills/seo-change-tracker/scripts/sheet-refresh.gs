// SEO change tracker: copies Search Console (and optionally GA4) figures into this Sheet every week.
// Read-only on Search Console and Google Analytics. Run "setup" once by hand; after that it runs by itself.
// Bind it to the Sheet (Extensions > Apps Script), link it to a standard Google Cloud project with the
// Search Console API (and the Analytics Data API for GA4) switched on, and use appsscript.json beside it.
// Published with the seo-change-tracker skill by Meili Wyss, CC BY 4.0.

// ---- Settings: fill these in ----
const SITE = 'sc-domain:example.com';   // the Search Console property, exactly as Search Console names it
const START = '2025-01-01';             // weeks run from this weekday; use the same weekday as first_week in tracker.json
const DAILY_FROM = '2026-01-01';        // the "daily" tab keeps every day from here; at or before first_week
const TIMEZONE = 'Europe/Berlin';       // when the weekly run happens
const RUN_DAY = ScriptApp.WeekDay.MONDAY;
const RUN_HOUR = 6;
// GA4 (optional): leave GA_PROPERTY empty to skip it. Counts consenting visitors only.
const GA_PROPERTY = '';                 // the numeric GA4 property id
const GA_FROM = '2026-01-01';           // first day to read
const GA_EVENTS = ['generate_lead'];    // conversion events to count, by page and by landing page

const WHOLE_SITE = '(whole site)';

function setup() {
  refresh();
  ScriptApp.getProjectTriggers().forEach(t => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('refresh').timeBased().everyWeeks(1)
    .onWeekDay(RUN_DAY).atHour(RUN_HOUR).inTimezone(TIMEZONE).create();
}

function refresh() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  ss.setSpreadsheetLocale('en_US');
  const today = Utilities.formatDate(new Date(), 'America/Los_Angeles', 'yyyy-MM-dd');
  const oldest = addDays_(today, -480);                     // Search Console keeps about 16 months
  let from = START;
  while (from < oldest) from = addDays_(from, 7);

  const days = {};                                          // "date|path" -> sums
  const add = (date, path, r, ai) => {
    const k = date + '|' + path;
    const s = days[k] || (days[k] = { date: date, path: path, c: 0, i: 0, p: 0, ac: 0, ai: 0 });
    if (ai) { s.ac += r.clicks; s.ai += r.impressions; }
    else { s.c += r.clicks; s.i += r.impressions; s.p += r.position * r.impressions; }
  };
  let last = '';
  query_(from, today, ['date'], false).forEach(r => {
    add(r.keys[0], WHOLE_SITE, r, false);
    if (r.keys[0] > last) last = r.keys[0];
  });
  if (!last) throw new Error('Search Console returned no data. Nothing was changed.');
  query_(from, today, ['date', 'page'], false).forEach(r => add(r.keys[0], path_(r.keys[1]), r, false));
  const aiFrom = from < '2026-05-18' ? '2026-05-18' : from;
  if (aiFrom <= last) {
    query_(aiFrom, last, ['date'], true).forEach(r => add(r.keys[0], WHOLE_SITE, r, true));
    query_(aiFrom, last, ['date', 'page'], true).forEach(r => add(r.keys[0], path_(r.keys[1]), r, true));
  }

  const all = Object.keys(days).map(k => days[k]).filter(s => s.date <= last);
  const weeks = {};
  all.forEach(s => {
    const w = weekStart_(s.date);
    if (addDays_(w, 6) > last) return;                      // complete weeks only
    const k = w + '|' + s.path;
    const t = weeks[k] || (weeks[k] = { date: w, path: s.path, c: 0, i: 0, p: 0, ac: 0, ai: 0 });
    ['c', 'i', 'p', 'ac', 'ai'].forEach(f => t[f] += s[f]);
  });
  write_(ss, 'weekly', 'week_start', Object.keys(weeks).map(k => weeks[k]), from);
  write_(ss, 'daily', 'date', all.filter(s => s.date >= DAILY_FROM), null);

  let gaLast = '', gaErr = '';
  if (GA_PROPERTY) {
    try { gaLast = refreshGa_(ss); } catch (e) { gaErr = String(e).slice(0, 300); }   // a GA4 error never stops the rest
  }

  const st = sheet_(ss, 'status');
  st.clearContents();
  st.getRange(1, 1, 8, 2).setNumberFormat('@').setValues([
    ['last_run_utc', new Date().toISOString()],
    ['latest_final_day', last],
    ['fetched_from', from],
    ['site', SITE],
    ['ga_latest_day', gaLast],
    ['ga_error', gaErr],
    ['ai_coverage_from', aiFrom <= last ? aiFrom : ''],
    ['ai_coverage_to', aiFrom <= last ? last : '']
  ]);
}

function query_(from, to, dimensions, aiOnly) {
  const url = 'https://www.googleapis.com/webmasters/v3/sites/' + encodeURIComponent(SITE) + '/searchAnalytics/query';
  const out = [];
  for (let startRow = 0; ; startRow += 25000) {
    const body = { startDate: from, endDate: to, type: 'web', dimensions: dimensions, rowLimit: 25000, startRow: startRow };
    if (aiOnly) body.scope = 'generativeAi';
    const res = UrlFetchApp.fetch(url, {
      method: 'post', contentType: 'application/json', payload: JSON.stringify(body),
      headers: { Authorization: 'Bearer ' + ScriptApp.getOAuthToken() }, muteHttpExceptions: true
    });
    if (res.getResponseCode() !== 200) {
      throw new Error('Search Console said ' + res.getResponseCode() + ': ' + res.getContentText().slice(0, 600));
    }
    const rows = JSON.parse(res.getContentText()).rows || [];
    rows.forEach(r => out.push(r));
    if (rows.length < 25000) return out;
  }
}

function write_(ss, name, dateHeader, items, keepBefore) {
  const sh = sheet_(ss, name);
  let rows = items.map(s => [s.date, s.path, s.c, s.i, s.i ? Math.round(s.p / s.i * 1000) / 1000 : '', s.ac, s.ai]);
  if (keepBefore && sh.getLastRow() > 1) {                  // keep weeks Search Console has already dropped
    rows = sh.getRange(2, 1, sh.getLastRow() - 1, 7).getValues()
      .filter(r => String(r[0]) < keepBefore).concat(rows);
  }
  rows.sort((a, b) => a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0);
  sh.clearContents();
  sh.getRange(1, 1, 1, 7).setValues([[dateHeader, 'path', 'clicks', 'impressions', 'position', 'ai_clicks', 'ai_impressions']]);
  sh.getRange(2, 1, rows.length, 2).setNumberFormat('@');
  sh.getRange(2, 1, rows.length, 7).setValues(rows);
  sh.setFrozenRows(1);
}

function sheet_(ss, name) { return ss.getSheetByName(name) || ss.insertSheet(name); }
function path_(u) { return String(u).replace(/^https?:\/\/[^\/]+/i, '').replace(/[?#].*$/, '') || '/'; }
function addDays_(d, n) { return new Date(Date.parse(d + 'T00:00:00Z') + n * 864e5).toISOString().slice(0, 10); }
function weekStart_(d) {
  const n = Math.floor((Date.parse(d + 'T00:00:00Z') - Date.parse(START + 'T00:00:00Z')) / 864e5);
  return addDays_(START, Math.floor(n / 7) * 7);
}

// ---- GA4: conversions per page and per landing page ----
function refreshGa_(ss) {
  const rows = [];
  gaQuery_(['date', 'pagePath', 'eventName'], ['eventCount'], { filter: { fieldName: 'eventName', inListFilter: { values: GA_EVENTS } } })
    .forEach(r => rows.push([gaDate_(r.dimensionValues[0].value), path_(r.dimensionValues[1].value), r.dimensionValues[2].value, Number(r.metricValues[0].value)]));
  gaQuery_(['date', 'pagePath'], ['screenPageViews'], null)
    .forEach(r => rows.push([gaDate_(r.dimensionValues[0].value), path_(r.dimensionValues[1].value), 'page_view', Number(r.metricValues[0].value)]));
  // the same page with and without a query string arrives as one path: add them up
  const sum = {};
  rows.forEach(r => { const k = r[0] + '|' + r[1] + '|' + r[2]; sum[k] = (sum[k] || 0) + r[3]; });
  const out = Object.keys(sum).map(k => { const p = k.split('|'); return [p[0], p[1], p[2], sum[k]]; })
    .sort((a, b) => a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : a[2] < b[2] ? -1 : a[2] > b[2] ? 1 : 0);
  const sh = sheet_(ss, 'ga_daily');
  sh.clearContents();
  sh.getRange(1, 1, 1, 4).setValues([['date', 'path', 'event', 'count']]);
  if (out.length) {
    sh.getRange(2, 1, out.length, 3).setNumberFormat('@');
    sh.getRange(2, 1, out.length, 4).setValues(out);
  }
  sh.setFrozenRows(1);

  // the same events by the page the visit STARTED on, and the visit's channel (Organic Search etc.)
  const land = {};
  gaQuery_(['date', 'landingPage', 'sessionDefaultChannelGroup', 'eventName'], ['eventCount'], { filter: { fieldName: 'eventName', inListFilter: { values: GA_EVENTS.concat(['session_start']) } } })
    .forEach(r => { const d = r.dimensionValues; const k = gaDate_(d[0].value) + '|' + path_(d[1].value) + '|' + d[2].value + '|' + d[3].value; land[k] = (land[k] || 0) + Number(r.metricValues[0].value); });
  const lout = Object.keys(land).map(k => { const p = k.split('|'); return [p[0], p[1], p[2], p[3], land[k]]; }).sort((a, b) => a.join('|') < b.join('|') ? -1 : 1);
  const lh = sheet_(ss, 'ga_landing');
  lh.clearContents();
  lh.getRange(1, 1, 1, 5).setValues([['date', 'landing_page', 'channel', 'event', 'count']]);
  if (lout.length) {
    lh.getRange(2, 1, lout.length, 4).setNumberFormat('@');
    lh.getRange(2, 1, lout.length, 5).setValues(lout);
  }
  lh.setFrozenRows(1);
  return out.length ? out[out.length - 1][0] : '';
}

function gaQuery_(dims, metrics, filter) {
  const url = 'https://analyticsdata.googleapis.com/v1beta/properties/' + GA_PROPERTY + ':runReport';
  const out = [];
  for (let offset = 0; ; offset += 100000) {
    const body = { dateRanges: [{ startDate: GA_FROM, endDate: 'yesterday' }], dimensions: dims.map(n => ({ name: n })),
      metrics: metrics.map(n => ({ name: n })), limit: 100000, offset: offset, keepEmptyRows: false };
    if (filter) body.dimensionFilter = filter;
    const res = UrlFetchApp.fetch(url, {
      method: 'post', contentType: 'application/json', payload: JSON.stringify(body),
      headers: { Authorization: 'Bearer ' + ScriptApp.getOAuthToken() }, muteHttpExceptions: true
    });
    if (res.getResponseCode() !== 200) throw new Error('Google Analytics said ' + res.getResponseCode() + ': ' + res.getContentText().slice(0, 600));
    const j = JSON.parse(res.getContentText());
    (j.rows || []).forEach(r => out.push(r));
    if (!j.rows || out.length >= (j.rowCount || 0)) return out;
  }
}

function gaDate_(d) { return d.slice(0, 4) + '-' + d.slice(4, 6) + '-' + d.slice(6, 8); }
