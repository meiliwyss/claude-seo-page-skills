// Adapted from Meili Wyss’s Keyword Surfer reader. CC BY 4.0.
// Optional reader for one already open results page. Pass the exact query as data.
// Returns text. Does not navigate, rewrite the page, or store the results.
async function readKeywordSurfer(expected) {
  if (typeof expected !== 'string' || !expected.trim()) throw new Error('Expected query required');
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const checks = [];
  const blocked = () => /\/sorry/.test(location.pathname) || !document.querySelector('#rso');
  for (let t = 0; t < 10 && blocked() && !/\/sorry/.test(location.pathname); t++) await sleep(500);
  if (blocked()) return 'checks: BLOCKED OR NO RESULTS, stopped, nothing collected';
  for (let t = 0; t < 20 && !document.querySelector('keyword-surfer-sidebar tbody tr'); t++) await sleep(500);
  const query = () => (document.querySelector('textarea[name=q],input[name=q]') || {}).value || '';
  const q = query();
  if (q.trim().toLowerCase() !== expected.trim().toLowerCase()) return 'checks: QUERY MISMATCH, stopped, nothing collected';
  const s = document.querySelector('keyword-surfer-sidebar');
  if (!s) checks.push('SURFER PANEL MISSING');
  const seen = new Set(); let total = '', pages = 0, lastFirst = '';
  if (s) {
    for (let pg = 0; pg < 5; pg++) {
      if (blocked()) return 'checks: BLOCKED, stopped, nothing collected';
      if (query() !== q) return 'checks: QUERY MISMATCH, stopped, nothing collected';
      const rows = [...s.querySelectorAll('tbody tr')].map(tr => [...tr.querySelectorAll('td')].map(x => x.textContent.trim()).filter(Boolean)).filter(c => c.length >= 3).map(c => c.slice(-3).join('|'));
      if (rows[0] === lastFirst) { checks.push('PAGINATION DID NOT ADVANCE'); break; }
      lastFirst = rows[0]; pages++; rows.forEach(r => seen.add(r));
      const pag = [...s.querySelectorAll('*')].find(e => e.children.length === 0 && /\d+\s*-\s*\d+\s+\D+\s+\d+/.test(e.textContent.trim()));
      if (!pag) break;
      const m = pag.textContent.match(/(\d+)\s*-\s*(\d+)\D+(\d[\d.,]*)/); total = m[3].replace(/\D/g, '');
      if (+m[2] >= +total || pg === 4) break;
      let box = pag.parentElement;
      while (box && box !== s && box.querySelectorAll('button').length < 2) box = box.parentElement;
      if (!box || box === s) break;
      const next = [...box.querySelectorAll('button')].filter(b =>
        /^(next|weiter|nächste|vorwärts|suivant|siguiente|avanti)\b/i.test(
          (b.getAttribute('aria-label') || b.title || b.textContent).trim()));
      if (next.length !== 1) break;
      const [nx] = next;
      if (nx.disabled || nx.getAttribute('aria-disabled') === 'true') break;
      nx.click(); await sleep(1200);
    }
    if (!total) checks.push('IDEA TOTAL UNKNOWN');
    else if (seen.size < +total) checks.push('PARTIAL IDEAS: ' + seen.size + ' of ' + total);
  }
  if (blocked()) return 'checks: BLOCKED, stopped, nothing collected';
  if (query() !== q) return 'checks: QUERY MISMATCH, stopped, nothing collected';
  const host = a => { try { return new URL(a.href).hostname.replace(/^www\./, '') } catch (e) { return '' } };
  const org = [...document.querySelectorAll('#rso h3')].map(h => host(h.closest('a') || {}) + ' ~ ' + h.textContent.slice(0, 70)).filter((v, i, a) => v.trim() !== '~' && a.indexOf(v) === i).slice(0, 10);
  if (org.length < 5) checks.push('FEWER THAN 5 ORGANIC RESULTS READ');
  const ads = [...document.querySelectorAll('#tads [data-text-ad], #tadsb [data-text-ad]')].map(e => host(e.querySelector('a[href^=http]') || {})).filter(Boolean);
  const heads = [...new Set([...document.querySelectorAll('[role=heading][aria-level="2"],h2')].map(e => e.textContent.trim().slice(0, 40)).filter(Boolean))].slice(0, 14);
  const paa = [...new Set([...document.querySelectorAll('[data-q]')].map(e => e.getAttribute('data-q')))].filter(Boolean).slice(0, 8);
  const rel = [...new Set([...document.querySelectorAll('#bres a, #botstuff a')].map(e => e.textContent.trim()).filter(t => t.length > 5 && t.length < 60))].slice(0, 12);
  const loc = ([...document.querySelectorAll('*')].find(e => e.children.length === 0 && /Region auswählen|Choose area|Update location/i.test(e.textContent)) || {}).parentElement;
  const bar = (document.querySelector('form[role=search]') || {}).innerText || '';
  const txt = ['QUERY: ' + q, 'DATE: ' + new Date().toISOString().slice(0, 10), 'SHOWN LOCATION: ' + (loc ? loc.innerText.replace(/\s+/g, ' ').slice(0, 60) : 'unknown'),
    'CHECKS: ' + (checks.join(' ; ') || 'all passed'), 'SURFER vol/cpc: ' + bar.replace(/\s+/g, ' '), 'SECTIONS: ' + heads.join(' ; '),
    'ADS(' + ads.length + '): ' + [...new Set(ads)].join(', '), 'ORGANIC:', ...org.map((o, i) => (i + 1) + '. ' + o),
    'PAA: ' + paa.join(' ; '), 'RELATED: ' + rel.join(' ; '),
    'IDEAS(' + seen.size + ' of ' + (total || '?') + ', ' + pages + ' pages, unfiltered) keyword|overlap|volume:', ...seen].join('\n');
  return txt;
}
