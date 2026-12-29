(() => {
  const root = document.querySelector('.gx');
  const doc = JSON.parse(root.dataset.doc);
  const el = id => document.getElementById('gx-' + id);
  let preview, edit, busy = false, page = 0, selected = 0, rows = [], drag, rect;
  const status = text => el('status').textContent = text;
  const prefs = () => ({engine:el('engine').value, language:el('language').value, dpi:+el('dpi').value});
  async function post(action, payload, done) {
    if (busy) return;
    busy = true;
    root.inert = true;
    status(action === 'preview' ? t('正在本地识别，请稍候…') : t('正在保存…'));
    try {
      const response = await fetch('/api/gallery/extract/' + (doc?.pid || 0) + '/' + action, {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({...payload, csrf:document.body.dataset.csrf, revision:doc?.revision, expected:doc?.expected})
      });
      if (!response.ok) throw Error();
      const data = await response.json();
      if (data.ok) done(data);
      else status(data.message || t('操作失败'));
    } catch { status(t('操作失败')); }
    finally { root.inert = false; busy = false; }
  }
  el('save').onclick = () => post('settings', prefs(), () => status(t('已保存')));
  if (!doc) return;
  const boxes = el('boxes');
  function place(box, coords) {
    const {w,h} = doc.pages[page];
    const [l,top,r,b] = coords;
    Object.assign(box.style, {left:l/w*100+'%', top:top/h*100+'%', width:(r-l)/w*100+'%', height:(b-top)/h*100+'%'});
  }
  function draw() {
    const {w,h} = doc.pages[page];
    el('page').value = page+1;
    el('prev').disabled = !page;
    el('next').disabled = page+1 === doc.pages.length;
    el('pdf').href = '/reader/' + doc.pid + '?page=' + (page+1);
    el('canvas').style.aspectRatio = w+'/'+h;
    const url = '/api/reader/'+doc.pid+'/page/'+page+'.png?scale=1.5&revision='+doc.revision;
    if (el('img').getAttribute('src') !== url) el('img').src = url;
    el('caption').textContent = rows[selected]?.legend || '';
    el('items').replaceChildren();
    boxes.replaceChildren();
    boxes.classList.toggle('draw', !!edit);
    rows.forEach((row,i) => {
      const button = document.createElement('button');
      button.dataset.kind = row.kind;
      button.setAttribute('aria-pressed', String(selected === i));
      button.textContent = row.label;
      button.disabled = !!edit;
      button.onclick = () => { selected = i; go(row.page); };
      const chip = button.cloneNode(true);
      const number = document.createElement('small');
      number.textContent = 'p. '+(row.page+1);
      button.append(number);
      el('items').append(button);
      if (row.page !== page) return;
      chip.className = 'gx-box';
      const tag = document.createElement('span');
      tag.textContent = row.label;
      chip.replaceChildren(tag);
      chip.onclick = button.onclick;
      place(chip, row.rect);
      boxes.append(chip);
    });
    const row = rows[selected];
    el('form').hidden = !edit;
    el('new').hidden = edit !== 'add';
    el('crop').hidden = !!(preview || edit || !row);
    el('add').hidden = !!(preview || edit);
    el('append').hidden = !!(preview || edit || row?.kind !== 't' || row.last+1 >= doc.pages.length);
    el('apply').hidden = el('cancel').hidden = !preview;
    el('preview').hidden = !!preview;
    for (const id of ['preview','paper']) el(id).disabled = !!edit;
    for (const id of ['engine','language','dpi','save']) el(id).disabled = !!(edit || preview);
    el('submit').disabled = !rect;
  }
  function go(number) {
    if (Number.isInteger(number)) page = Math.min(doc.pages.length-1, Math.max(0, number));
    rect = drag = null;
    if (!edit && rows[selected]?.page !== page) selected = rows.findIndex(row => row.page === page);
    draw();
  }
  function refresh(focus) {
    const [figs, tables] = (preview || doc).items;
    rows = [...figs.map(f => ({...f,kind:'f',segment:0})),
            ...tables.flatMap(tbl => tbl.parts.map((p,segment) => ({...p, label:tbl.label,legend:tbl.legend,
              kind:'t',segment,last:tbl.parts.at(-1).page,count:tbl.parts.length})))];
    rows.sort((a,b) => a.page-b.page || a.rect[1]-b.rect[1]);
    selected = Math.max(0, rows.findIndex(row => row.label === focus?.label && row.page === focus?.page));
    el('count').textContent = figs.length+' '+t('图')+' · '+tables.length+' '+t('表');
    go(rows[selected]?.page ?? page);
  }
  el('prev').onclick = () => go(page-1);
  el('next').onclick = () => go(page+1);
  el('page').onchange = e => go(+e.target.value-1);
  el('paper').onchange = e => location.href = '/gallery/extract?paper='+e.target.value;
  el('preview').onclick = () => post('preview', prefs(), data => {
    preview = data;
    const count = data.items[0].length + data.items[1].length;
    status(t('仅预览，尚未写入')+' · '+(doc.items[0].length+doc.items[1].length)+' → '+count+' '+t('项')
      +(data.warnings.length ? ' · '+t('以下组件不可用，已回退')+' '+data.warnings.join(', ') : ''));
    refresh(rows[selected]);
  });
  el('cancel').onclick = () => { preview = null; status(''); refresh(rows[selected]); };
  function saved(data, focus) {
    doc.items = data.items;
    doc.expected = data.expected;
    edit = preview = null;
    refresh(focus);
    status(t('已保存'));
  }
  el('apply').onclick = () => post('apply', {token:preview.token}, data => saved(data, rows[selected]));
  for (const action of ['add','crop','append','abort']) el(action).onclick = () => {
    edit = action === 'abort' ? null : action;
    el('label').value = el('legend').value = '';
    status('');
    go(action === 'append' ? rows[selected].last+1 : action === 'abort' ? rows[selected]?.page : page);
  };
  el('kind').onchange = () => el('label').placeholder = el('kind').value === 't' ? 'Table 1' : 'Fig. 1';
  function point(e) {
    const b = boxes.getBoundingClientRect(), {w,h} = doc.pages[page];
    return [Math.min(w, Math.max(0, (e.clientX-b.left)*w/b.width)),
            Math.min(h, Math.max(0, (e.clientY-b.top)*h/b.height))];
  }
  boxes.onpointerdown = e => {
    if (!edit || e.button !== 0 || drag || !el('img').naturalWidth) return;
    boxes.setPointerCapture(e.pointerId);
    boxes.querySelector('.draft')?.remove();
    const box = document.createElement('div');
    box.className = 'gx-box draft';
    boxes.append(box);
    drag = {start:point(e), id:e.pointerId, box};
    rect = null;
    el('submit').disabled = true;
  };
  boxes.onpointermove = e => {
    if (!drag || drag.id !== e.pointerId) return;
    const [x,y] = drag.start, [a,b] = point(e);
    rect = [Math.min(x,a),Math.min(y,b),Math.max(x,a),Math.max(y,b)];
    place(drag.box, rect);
  };
  boxes.onpointercancel = () => { drag = rect = null; boxes.querySelector('.draft')?.remove(); };
  boxes.onpointerup = e => {
    if (drag?.id !== e.pointerId) return;
    boxes.onpointermove(e);
    drag = null;
    el('submit').disabled = rect[2]-rect[0]<8 || rect[3]-rect[1]<8;
  };
  el('submit').onclick = () => {
    const row = rows[selected], add = edit === 'add', append = edit === 'append';
    const body = {add, append, page, rect, kind:add ? el('kind').value : row.kind,
      label:add ? el('label').value.trim() : row.label, legend:el('legend').value.trim(),
      segment:add ? 0 : append ? row.count : row.segment};
    post('crop', body, data => saved(data, body));
  };
  refresh();
})();
