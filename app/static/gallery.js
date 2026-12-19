// Full-screen viewer for a folder page: arrows, swipe, download, and "Save to phone" (Web Share).
(() => {
  const links = [...document.querySelectorAll('.tile > a')];
  const lb = document.getElementById('lb');
  if (!lb || !links.length) return;
  const img = lb.querySelector('img');
  const count = lb.querySelector('.lb-count');
  const dl = lb.querySelector('.lb-dl');
  const save = lb.querySelector('.lb-save');
  let i = 0;
  const canShareFiles = !!(navigator.canShare && navigator.share) && /iPhone|iPad|Android/i.test(navigator.userAgent);

  function show(n) {
    i = (n + links.length) % links.length;
    const a = links[i];
    img.src = a.getAttribute('href');
    count.textContent = `${i + 1} of ${links.length}`;
    dl.href = a.dataset.orig;
    save.hidden = !canShareFiles;
    // warm the neighbours
    [i + 1, i - 1].forEach(k => { const b = links[(k + links.length) % links.length]; if (b) new Image().src = b.getAttribute('href'); });
  }
  function open(n) { show(n); lb.hidden = false; document.body.style.overflow = 'hidden'; }
  function close() { lb.hidden = true; img.removeAttribute('src'); document.body.style.overflow = ''; }

  links.forEach((a, n) => a.addEventListener('click', e => { e.preventDefault(); open(n); }));
  lb.querySelector('.lb-x').onclick = close;
  lb.querySelector('.lb-prev').onclick = () => show(i - 1);
  lb.querySelector('.lb-next').onclick = () => show(i + 1);
  lb.addEventListener('click', e => { if (e.target === lb) close(); });
  document.addEventListener('keydown', e => {
    if (lb.hidden) return;
    if (e.key === 'Escape') close();
    if (e.key === 'ArrowLeft') show(i - 1);
    if (e.key === 'ArrowRight') show(i + 1);
  });
  let x0 = null;
  lb.addEventListener('touchstart', e => { x0 = e.touches[0].clientX; }, { passive: true });
  lb.addEventListener('touchend', e => {
    if (x0 === null) return;
    const dx = e.changedTouches[0].clientX - x0; x0 = null;
    if (Math.abs(dx) > 50) show(dx < 0 ? i + 1 : i - 1);
  });

  save.onclick = async () => {
    const a = links[i];
    const label = save.textContent;
    save.textContent = 'Preparing…';
    try {
      const blob = await (await fetch(a.dataset.orig)).blob();
      const file = new File([blob], a.dataset.name, { type: blob.type || 'image/jpeg' });
      if (navigator.canShare({ files: [file] })) await navigator.share({ files: [file] });
      else location.href = a.dataset.orig;
    } catch (err) { if (err.name !== 'AbortError') location.href = a.dataset.orig; }
    save.textContent = label;
  };
})();
