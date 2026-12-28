(() => {
const gallery = document.querySelector('.gallery');
// Keep a shortlist while switching papers, categories and pages in this tab.
const boxes = [...gallery.querySelectorAll('.gal-check input')];
const compare = document.getElementById('gal-compare');
const exporter = document.getElementById('gal-export');
const clear = document.getElementById('gal-clear');
const tray = gallery.querySelector('.gal-picked');
const hint = tray.firstElementChild;
const selectionKey = 'papermap.gallery.selection';
let selected = new Map();
function restore() {
  try { selected = new Map(JSON.parse(sessionStorage.getItem(selectionKey) || '[]')); }
  catch { /* In-memory selection still works when storage is disabled. */ }
  paint();
}
function paint() {
  boxes.forEach(box => {
    box.checked = selected.has(box.value);
    box.closest('.gal-item').classList.toggle('is-picked', box.checked);
  });
  compare.disabled = selected.size < 2;
  exporter.disabled = !selected.size;
  exporter.dataset.items = JSON.stringify([...selected.keys()]);
  compare.querySelector('span').textContent = selected.size;
  clear.hidden = selected.size === 0;
  tray.replaceChildren();
  if (!selected.size) tray.append(hint);
  for (const [key, label] of selected) {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'secondary';
    chip.textContent = label + ' ×';
    chip.title = t('移出对比');
    chip.addEventListener('click', () => { selected.delete(key); save(); });
    tray.append(chip);
  }
}
function save() {
  try { sessionStorage.setItem(selectionKey, JSON.stringify([...selected])); } catch {}
  paint();
}
boxes.forEach(box => box.addEventListener('change', () => {
  if (box.checked && selected.size >= 6) {
    box.checked = false;
    window.pmToast(t('请勾选 2 至 6 张不同的图表。'));
    return;
  }
  if (box.checked) selected.set(box.value, box.dataset.name);
  else selected.delete(box.value);
  save();
}));
clear.addEventListener('click', () => { selected.clear(); save(); });
compare.addEventListener('click', () => {
  const params = new URLSearchParams();
  for (const key of selected.keys()) params.append('item', key);
  location.href = '/gallery/compare?' + params;
});
window.addEventListener('pageshow', restore);
restore();

const filters = gallery.querySelector('.gal-tools');
filters.addEventListener('change', e => {
  if (e.target.matches('select, input[type=checkbox]')) filters.requestSubmit();
});
gallery.addEventListener('click', e => {
  const card = e.target.closest('.fig-card, .tbl-card');
  if (!card || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
  e.preventDefault();
  if (card.dataset.fig) {
    window.pmOpenFigure(JSON.parse(card.dataset.fig));
  } else {
    const dialog = document.getElementById(card.getAttribute('aria-controls'));
    dialog.showModal();
    dialog.querySelector('.gal-body').scrollTop = 0;
  }
});
gallery.querySelectorAll('.gal-table').forEach(dialog => {
  dialog.addEventListener('click', e => { if (e.target === dialog) dialog.close(); });
});

// The lightbox updates the saved state without navigating away from this page.
const referenceCount = gallery.querySelector('#gal-ref-count');
gallery.addEventListener('pm-figure-changed', e => {
  const card = e.target, { wasRef, figure } = e.detail;
  const n = Number(referenceCount.dataset.count) + Number(!!figure.is_ref) - Number(wasRef);
  referenceCount.textContent = referenceCount.dataset.count = n;
  card.querySelector('.fig-ref-note').textContent = figure.is_ref ? figure.ref_note || '' : '';
  const tags = card.querySelector('.fig-types');
  tags.replaceChildren();
  const medical = card.querySelector('.gal-clinical');
  medical.querySelectorAll('i').forEach(tag => {
    if (['forest', 'survival'].includes(tag.dataset.category) && !figure.types.includes(tag.dataset.category)) tag.remove();
  });
  for (const key of (figure.types || []).slice(0, 3)) {
    if (medical.querySelector('[data-category="' + CSS.escape(key) + '"]')) continue;
    const button = document.querySelector('#lb_types [data-type="' + CSS.escape(key) + '"]');
    if (button) tags.appendChild(document.createElement('i')).textContent = button.textContent;
  }
});

const picked = new URLSearchParams(location.search);
gallery.querySelector('[data-export-board]')?.addEventListener('click', async e => {
  const b = e.currentTarget;
  b.disabled = true;
  try {
    const result = await window.pmApi('/api/figures/refs/export', {
      gallery: true, paper: Number(picked.get('paper')) || null, year: Number(picked.get('year')),
      scope: picked.get('scope') || '', kind: picked.get('kind') || '', q: picked.get('q') || '',
      main: Number(picked.get('main')), category: picked.get('category') || ''
    });
    window.pmToast(result.ok ? t('已导出') + ' ' + result.count + ' ' + t('张参考图到知识库：') + result.relative :
      result.message || t('操作失败'), 6000);
  } catch { window.pmToast(t('操作失败')); }
  finally { b.disabled = false; }
});
if (picked.has('pick') && /^\d+$/.test(picked.get('paper')) && /^\d+$/.test(picked.get('pick'))) {
  fetch('/api/figures/'+picked.get('paper')).then(r=>r.json()).then(rows=>{
    const f=rows.find(item=>item.id===Number(picked.get('pick')));
    if(f){ pmOpenFigure({...f,paper_id:Number(picked.get('paper'))});document.querySelector('#lb_recrop')?.click(); }
  }).catch(()=>window.pmToast(t('图表已更新，请刷新页面后重新打开。')));
}
document.querySelector('#pmc-load')?.addEventListener('click', async e => {
  const b = e.currentTarget, msg = document.getElementById('pmc-status');
  b.disabled = true;
  msg.textContent = t('正在核对开放全文…');
  try {
    const result = await window.pmApi('/api/tables/' + b.dataset.pid + '/pmc');
    if (result.ok) location.reload();
    else msg.textContent = result.message || t('操作失败');
  } catch { msg.textContent = t('操作失败'); }
  finally { b.disabled = false; }
});
document.querySelectorAll('.tbl-draft').forEach(a => a.addEventListener('click', async e => {
  e.preventDefault();
  const message = a.parentElement.nextElementSibling;
  message.textContent = '';
  if (a.getAttribute('aria-busy') === 'true') return;
  a.setAttribute('aria-busy','true');
  a.textContent = t('识别中…');
  try {
    const response = await fetch(a.href);
    if (!response.ok) {
      message.textContent = response.status === 422 ? await response.text() : t('图表已更新，请刷新页面后重新打开。');
      return;
    }
    const file = document.createElement('a');
    file.download = response.headers.get('content-disposition')?.match(/filename="([^"]+)"/)?.[1] || 'table-draft.csv';
    file.href = URL.createObjectURL(await response.blob());
    file.click();
    setTimeout(() => URL.revokeObjectURL(file.href), 30000);
  } catch { message.textContent = t('操作失败'); }
  finally { a.removeAttribute('aria-busy'); a.textContent = t('CSV 草稿'); }
}));
})();
