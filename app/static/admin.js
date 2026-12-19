// Admin: upload a folder of numbered photo folders, and list the links to send out.
(() => {
  const root = document.querySelector('.admin');
  const CODE = root.dataset.code;
  const LABEL = root.dataset.label;
  const IMG = /\.(jpe?g|png|webp|gif|tiff?|bmp)$/i;
  const drop = document.getElementById('drop');
  const pick = document.getElementById('pick');
  const prog = document.getElementById('prog');
  const bar = prog.querySelector('i');
  const ptext = prog.querySelector('.ptext');
  const withCode = url => CODE ? `${url}?code=${encodeURIComponent(CODE)}` : url;

  if (!CODE) document.querySelector('.ifcode').hidden = true;

  async function refreshLinks() {
    const data = await (await fetch('/admin/api/list', { cache: 'no-store' })).json();
    document.getElementById('sitelink').value = withCode(`${BASE_URL}/`);
    const tb = document.querySelector('#links tbody');
    tb.innerHTML = '';
    for (const [folder, files] of Object.entries(data)) {
      const tr = document.createElement('tr');
      const url = withCode(`${BASE_URL}/f/${encodeURIComponent(folder)}`);
      tr.innerHTML = `<td>${LABEL} ${folder}<br><small style="font-weight:400;color:#6b706c">${Object.keys(files).length} photos</small></td>
        <td><input readonly></td>
        <td><button class="linkbtn" data-copy>Copy</button><a class="linkbtn" target="_blank">Open</a><button class="linkbtn" data-del>Delete</button></td>`;
      tr.querySelector('input').value = url;
      tr.querySelector('a').href = url;
      tr.querySelector('[data-copy]').onclick = e => copy(url, e.target);
      tr.querySelector('[data-del]').onclick = async () => {
        if (!confirm(`Delete ${LABEL} ${folder} and its photos from the server?`)) return;
        await fetch(`/admin/api/delete?folder=${encodeURIComponent(folder)}`, { method: 'POST' });
        refreshLinks();
      };
      tb.appendChild(tr);
    }
    if (!tb.children.length) tb.innerHTML = '<tr><td colspan="3" style="color:#6b706c;font-weight:400">No photos uploaded yet.</td></tr>';
    return data;
  }

  function copy(text, btn) {
    const done = () => { const t = btn.textContent; btn.textContent = 'Copied!'; setTimeout(() => (btn.textContent = t), 1200); };
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(done);
    else { const ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove(); done(); }
  }
  document.querySelectorAll('.copy').forEach(b => (b.onclick = () => copy(document.getElementById(b.dataset.for).value, b)));

  // "100CANON/01/IMG_1.jpg" or "01/IMG_1.jpg" → folder "01", name "IMG_1.jpg"
  function place(path) {
    const parts = path.split('/').filter(Boolean);
    if (parts.length < 2) return null;
    return { folder: parts[parts.length - 2], name: parts[parts.length - 1] };
  }

  async function readEntries(entry, prefix = '') {
    if (entry.isFile) return new Promise(res => entry.file(f => res([{ file: f, path: prefix + entry.name }]), () => res([])));
    if (!entry.isDirectory) return [];
    const reader = entry.createReader();
    let all = [], batch;
    do { batch = await new Promise(res => reader.readEntries(res, () => res([]))); all = all.concat(batch); } while (batch.length);
    const nested = await Promise.all(all.map(e => readEntries(e, prefix + entry.name + '/')));
    return nested.flat();
  }

  async function upload(items) {
    const existing = await refreshLinks();
    const jobs = [];
    let skipped = 0, ignored = 0;
    for (const { file, path } of items) {
      const p = place(path);
      if (!p || !IMG.test(p.name) || p.name.startsWith('.')) { ignored++; continue; }
      if (existing[p.folder] && existing[p.folder][p.name] === file.size) { skipped++; continue; }
      jobs.push({ file, ...p });
    }
    prog.hidden = false;
    if (!jobs.length) { bar.style.width = '100%'; ptext.textContent = `Nothing new to upload (${skipped} already there).`; return; }
    const total = jobs.reduce((s, j) => s + j.file.size, 0);
    let sent = 0, done = 0, failed = [];
    const t0 = Date.now();
    const tick = () => {
      bar.style.width = `${(100 * sent / total).toFixed(1)}%`;
      const mb = (sent / 1048576).toFixed(0), tmb = (total / 1048576).toFixed(0);
      ptext.textContent = `Uploading ${done} of ${jobs.length} photos · ${mb} / ${tmb} MB`;
    };
    const one = j => new Promise(res => {
      const xhr = new XMLHttpRequest();
      let last = 0;
      xhr.open('PUT', `/admin/api/upload?folder=${encodeURIComponent(j.folder)}&name=${encodeURIComponent(j.name)}`);
      xhr.upload.onprogress = e => { sent += e.loaded - last; last = e.loaded; tick(); };
      xhr.onload = () => { sent += j.file.size - last; done++; if (xhr.status !== 200) failed.push(`${j.folder}/${j.name}`); tick(); res(); };
      xhr.onerror = () => { sent += j.file.size - last; done++; failed.push(`${j.folder}/${j.name}`); tick(); res(); };
      xhr.send(j.file);
    });
    const queue = [...jobs];
    await Promise.all([0, 1, 2].map(async () => { while (queue.length) await one(queue.shift()); }));
    const secs = Math.round((Date.now() - t0) / 1000);
    bar.style.width = '100%';
    ptext.textContent = failed.length
      ? `Done, but ${failed.length} didn't upload: ${failed.join(', ')}. Drop the folder again to retry just those.`
      : `✅ Uploaded ${jobs.length} photos in ${secs}s${skipped ? ` (${skipped} were already there)` : ''}.`;
    refreshLinks();
  }

  pick.onchange = () => upload([...pick.files].map(f => ({ file: f, path: f.webkitRelativePath || f.name })));
  ['dragenter', 'dragover'].forEach(t => drop.addEventListener(t, e => { e.preventDefault(); drop.classList.add('over'); }));
  ['dragleave', 'drop'].forEach(t => drop.addEventListener(t, () => drop.classList.remove('over')));
  drop.addEventListener('drop', async e => {
    e.preventDefault();
    const entries = [...e.dataTransfer.items].map(it => it.webkitGetAsEntry && it.webkitGetAsEntry()).filter(Boolean);
    const files = (await Promise.all(entries.map(en => readEntries(en)))).flat();
    upload(files);
  });

  refreshLinks();
})();
