// Admin "Visits" page: everything is worked out here from the raw events, in your own time zone.
(() => {
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  let data = { events: [], label: 'Group' };
  const KIND = {
    home: 'Opened the site', group: 'Viewed', photo: 'Downloaded a photo from', zip: 'Downloaded the zip of',
    locked: 'Opened the site without the code',
  };
  try { $('inclHome').checked = localStorage.getItem('sp_inclHome') === '1'; } catch (e) {}

  function dayKey(d) { return `${d.getFullYear()}-${d.getMonth() + 1}-${d.getDate()}`; }
  function when(ts) {
    const d = new Date(ts * 1000), now = new Date();
    const t = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    if (dayKey(d) === dayKey(now)) return `Today ${t}`;
    const y = new Date(now); y.setDate(now.getDate() - 1);
    if (dayKey(d) === dayKey(y)) return `Yesterday ${t}`;
    return `${d.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' })} ${t}`;
  }

  function render() {
    const L = data.label;
    const ev = data.events.filter(e => $('inclHome').checked || !e.home);
    const visitors = new Set(ev.map(e => e.visitor));
    const views = ev.filter(e => e.kind === 'home' || e.kind === 'group').length;
    const photos = ev.filter(e => e.kind === 'photo').length;
    const zips = ev.filter(e => e.kind === 'zip').length;
    const dayAgo = Date.now() / 1000 - 86400;
    const today = new Set(ev.filter(e => e.ts > dayAgo).map(e => e.visitor)).size;
    const last = ev[0] ? when(ev[0].ts) : '—';
    $('kpis').innerHTML = [
      ['Visitors', visitors.size, `${today} in the last 24 hours`],
      ['Page views', views, ''],
      ['Photos downloaded', photos, ''],
      [`${L} zips downloaded`, zips, ''],
      ['Last activity', last, ''],
    ].map(([k, v, sub]) => `<div class="kpi"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div><div class="s">${esc(sub)}</div></div>`).join('');

    // last 14 days: unique visitors per day
    const days = [];
    for (let i = 13; i >= 0; i--) { const d = new Date(); d.setHours(0, 0, 0, 0); d.setDate(d.getDate() - i); days.push(d); }
    const per = Object.fromEntries(days.map(d => [dayKey(d), new Set()]));
    ev.forEach(e => { const k = dayKey(new Date(e.ts * 1000)); if (per[k]) per[k].add(e.visitor); });
    const max = Math.max(1, ...Object.values(per).map(s => s.size));
    $('days').innerHTML = days.map(d => {
      const n = per[dayKey(d)].size;
      return `<div class="day" title="${n} visitor${n === 1 ? '' : 's'}"><span class="n">${n || ''}</span><i style="height:${(100 * n / max).toFixed(0)}%"></i><span class="d">${d.toLocaleDateString([], { month: 'numeric', day: 'numeric' })}</span></div>`;
    }).join('');

    // per group
    const g = {};
    ev.filter(e => e.grp).forEach(e => {
      const r = g[e.grp] ||= { views: 0, photos: 0, zips: 0, people: new Set(), last: 0 };
      if (e.kind === 'group') r.views++;
      if (e.kind === 'photo') r.photos++;
      if (e.kind === 'zip') r.zips++;
      r.people.add(e.visitor); r.last = Math.max(r.last, e.ts);
    });
    const names = Object.keys(g).sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
    $('groups').innerHTML = names.length
      ? `<thead><tr><th>${esc(L)}</th><th>Visitors</th><th>Views</th><th>Photos downloaded</th><th>Zip downloads</th><th>Last activity</th></tr></thead><tbody>` +
        names.map(n => { const r = g[n]; return `<tr><td><b>${esc(L)} ${esc(n)}</b></td><td>${r.people.size}</td><td>${r.views}</td><td>${r.photos}</td><td>${r.zips}</td><td>${when(r.last)}</td></tr>`; }).join('') + '</tbody>'
      : '<tbody><tr><td class="none">No group has been opened yet.</td></tr></tbody>';

    // recent
    const recent = ev.slice(0, 150);
    $('recent').innerHTML = recent.length
      ? '<thead><tr><th>When</th><th>Visitor</th><th>Device</th><th>What</th></tr></thead><tbody>' + recent.map(e => {
          const what = `${KIND[e.kind] || e.kind}${e.grp ? ` <b>${esc(L)} ${esc(e.grp)}</b>` : ''}${e.item ? ` <span class="muted">(${esc(e.item)})</span>` : ''}`;
          return `<tr><td class="nowrap">${when(e.ts)}</td><td><code>${esc(e.visitor.slice(0, 6))}</code>${e.home ? ' <span class="tag">home</span>' : ''}</td><td>${esc(e.device)}</td><td>${what}</td></tr>`;
        }).join('') + '</tbody>'
      : '<tbody><tr><td class="none">No visits yet. They\'ll show up here as soon as people open the link.</td></tr></tbody>';
  }

  async function load() {
    try {
      data = await (await fetch('/admin/api/stats', { cache: 'no-store' })).json();
      $('updated').textContent = `Updated ${new Date().toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })} · refreshes every minute`;
      render();
    } catch (e) { $('updated').textContent = 'Couldn\'t load visits. Retrying…'; }
  }
  $('inclHome').onchange = () => { try { localStorage.setItem('sp_inclHome', $('inclHome').checked ? '1' : '0'); } catch (e) {} render(); };
  load();
  setInterval(load, 60000);
})();
