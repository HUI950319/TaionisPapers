(() => {
const gallery = document.querySelector('.gallery');
const editor = document.getElementById('gal-editor');
const text = editor.querySelector('textarea');
const exporter = document.getElementById('gal-export');
const chooser = document.getElementById('gal-exporter');
const withNotes = chooser.querySelector('input');
const formats = [...chooser.querySelectorAll('[data-format]')];
const noteOf = bar => JSON.parse(bar.dataset.note);
let editing, batch;

function message(dialog, error = '') {
  dialog.querySelector('[role=alert]').textContent = error;
}
for (const dialog of [editor, chooser]) {
  dialog.querySelectorAll('[data-dismiss]').forEach(b => b.onclick = () => dialog.close());
  dialog.addEventListener('cancel', e => { if (dialog.hasAttribute('aria-busy')) e.preventDefault(); });
}
function busy(dialog, on) {
  if (on) dialog.setAttribute('aria-busy', 'true');
  else dialog.removeAttribute('aria-busy');
  dialog.querySelectorAll('button,textarea,input').forEach(b => b.disabled = on);
}
function refresh(bar, data) {
  const fav = bar.querySelector('.gal-favorite');
  const deltas = {
    favorites: Number(data.favorite) - Number(fav.getAttribute('aria-pressed') === 'true'),
    annotated: Number(!!data.note) - Number(!!noteOf(bar))
  };
  fav.setAttribute('aria-pressed', String(data.favorite));
  fav.querySelector('span').textContent = data.favorite ? t('已收藏') : t('收藏');
  bar.dataset.note = JSON.stringify(data.note);
  bar.querySelector('.gal-note').textContent = data.note;
  bar.querySelector('.gal-annotate span').textContent = data.note ? t('已批注') : t('批注');
  for (const [tab, diff] of Object.entries(deltas)) {
    const count = gallery.querySelector('[data-tab-count="' + tab + '"]');
    if (!count || !diff) continue;
    count.textContent = count.dataset.count = Math.max(0, Number(count.dataset.count) + diff);
    if (gallery.dataset.tab === tab && diff < 0) location.reload();
  }
}
function counter() {
  editor.querySelector('output').textContent = text.value.length + ' / 4000';
}
text.addEventListener('input', counter);
gallery.addEventListener('click', async e => {
  const button = e.target.closest('.gal-actions button');
  if (!button) return;
  const bar = button.closest('.gal-actions');
  if (button.matches('.gal-favorite')) {
    button.disabled = true;
    try {
      const data = await window.pmApi('/api/gallery/mark', {
        item: bar.dataset.item, favorite: button.getAttribute('aria-pressed') !== 'true'
      });
      if (data.ok) refresh(bar, data);
    } catch { window.pmToast(t('操作失败')); }
    finally { button.disabled = false; }
    return;
  }
  const card = bar.closest('.gal-item, .gal-source');
  const table = card.querySelector('.tbl-card');
  const panel = table ? document.getElementById(table.getAttribute('aria-controls')) : card;
  const previews = [...panel.querySelectorAll('img')].map(src => {
    const img = document.createElement('img');
    img.src = src.closest('.gal-image, .gal-body') ? src.src : src.src.replace('scale=1&', 'scale=2&');
    img.alt = src.alt || bar.dataset.name;
    return img;
  });
  editing = {bar, previous: noteOf(bar)};
  text.value = editing.previous;
  counter();
  message(editor);
  editor.querySelector('.gal-edit-body strong').textContent = bar.dataset.name;
  editor.querySelector('.gal-note-images').replaceChildren(...previews);
  editor.showModal();
  editor.querySelector('.gal-note-images').scrollTop = 0;
});
editor.querySelector('form').addEventListener('submit', async e => {
  e.preventDefault();
  const {bar, previous} = editing;
  busy(editor, true);
  try {
    const result = await window.pmApi('/api/gallery/mark', {item: bar.dataset.item, previous, note: text.value});
    if (!result.ok) return message(editor, result.message || t('操作失败'));
    editor.close();
    refresh(bar, result);
    window.pmToast(result.note ? t('已保存批注') : t('已移除批注'));
  } catch { message(editor, t('操作失败')); }
  finally { busy(editor, false); }
});

exporter.addEventListener('click', async () => {
  const items = JSON.parse(exporter.dataset.items);
  const request = {items, reading: Number(exporter.dataset.reading || 0), source_key: exporter.dataset.key};
  exporter.disabled = true;
  try {
    const info = await window.pmApi('/api/gallery/export/preview', request);
    if (!info.ok) return;
    batch = {...request, version: info.version};
    chooser.querySelector('ol').replaceChildren(...info.names.map(name => {
      const line = document.createElement('li');
      line.textContent = name;
      return line;
    }));
    const status = chooser.querySelector('[role=status]');
    status.textContent = info.joint ? t('将附上逐项解读、联合分析和局限。') :
      info.findings ? t('将附上已保存的单图医学解读。') + ' (' + info.findings + '/' + items.length + ')' :
      t('未匹配到解读，本次仅导出图表和来源。');
    withNotes.checked = false;
    withNotes.parentElement.hidden = !info.notes;
    withNotes.nextElementSibling.textContent = '(' + info.notes + ')';
    message(chooser);
    chooser.showModal();
  } catch { window.pmToast(t('操作失败')); }
  finally { exporter.disabled = !JSON.parse(exporter.dataset.items).length; }
});
for (const b of formats) b.addEventListener('click', async () => {
  const fmt = b.dataset.format;
  const label = b.textContent;
  busy(chooser, true);
  message(chooser);
  b.textContent = t('正在导出…');
  try {
    const response = await fetch('/api/gallery/export/' + fmt, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({...batch, csrf: document.body.dataset.csrf, notes: withNotes.checked})
    });
    if (!response.ok || !response.headers.get('content-disposition')?.startsWith('attachment')) {
      const result = await response.json().catch(() => ({}));
      return message(chooser, result.message || t('操作失败'));
    }
    const file = document.createElement('a');
    file.href = URL.createObjectURL(await response.blob());
    file.download = 'Taionis-Gallery.' + fmt;
    file.click();
    setTimeout(() => URL.revokeObjectURL(file.href), 30000);
    chooser.close();
  } catch { message(chooser, t('操作失败')); }
  finally { busy(chooser, false); b.textContent = label; }
});
window.addEventListener('pageshow', e => { if (e.persisted) location.reload(); });
})();
