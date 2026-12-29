(() => {
  const form = document.getElementById('mx-filters');
  if (!form) return;
  const {state, paper, test, sort, q} = form.elements;
  const list = document.getElementById('mx-rows');
  const rows = [...list.querySelectorAll('.mx-result')];
  const cells = [...document.querySelectorAll('.mx-cell')];
  const text = new Map();
  let sorted = '';

  function apply() {
    const key = sort.value;
    if (key !== sorted) {
      const order = rows.slice();
      if (key) order.sort((a, b) => {
        const left = a.dataset[key], right = b.dataset[key];
        if (!left || !right) return Number(!left) - Number(!right);
        return key === 'year' ? Number(right) - Number(left) : left.localeCompare(right, undefined, {numeric:true});
      });
      list.append(...order);
      sorted = key;
    }
    const terms = q.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    let count = 0;
    for (const row of rows) {
      const d = row.dataset;
      let show = (!paper.value || d.number === paper.value) && (!state.value || d.state === state.value)
        && (!test.value || d.test === test.value);
      if (show && terms.length) {
        if (!text.has(row)) text.set(row, row.textContent.toLowerCase());
        show = terms.every(term => text.get(row).includes(term));
      }
      row.hidden = !show;
      if (show) count++;
    }
    for (const {dataset:d, classList} of cells) {
      classList.toggle('mx-active', d.number === paper.value && d.state === state.value && d.test === test.value);
    }
    document.getElementById('mx-count').textContent = count;
    document.getElementById('mx-empty').hidden = count > 0;
    list.hidden = count === 0;
  }

  form.addEventListener('submit', e => e.preventDefault());
  form.addEventListener('input', e => {
    if (e.target === state && state.value !== 'confirmed') test.value = '';
    if (e.target === test && test.value) state.value = 'confirmed';
    apply();
  });
  // Native reset restores the controls after the event and its microtasks.
  form.addEventListener('reset', () => setTimeout(apply, 0));
  for (const cell of cells) cell.addEventListener('click', () => {
    paper.value = cell.dataset.number;
    state.value = cell.dataset.state;
    test.value = cell.dataset.test;
    q.value = '';
    apply();
    form.scrollIntoView({block:'nearest'});
    list.querySelector('.mx-result:not([hidden]) summary')?.focus();
  });
  function followCitation() {
    const row = document.getElementById(location.hash.slice(1));
    if (!row?.classList.contains('mx-result')) return;
    if (row.hidden) {
      paper.value = test.value = q.value = '';
      state.value = row.dataset.state;
      apply();
    }
    row.open = true;
    row.scrollIntoView({block:'start'});
  }
  apply();
  window.addEventListener('hashchange', followCitation);
  followCitation();

  // A continued table or the same figure in several results is still just one comparison item.
  const picks = [...list.querySelectorAll('[data-pick]')];
  const selected = new Map();
  const tray = document.getElementById('mx-tray');
  const compare = tray.querySelector('[data-compare]');
  function paint() {
    for (const box of picks) {
      box.checked = selected.has(box.value);
      box.disabled = !box.checked && selected.size >= 6;
    }
    tray.hidden = !selected.size;
    tray.querySelector('span').textContent = [...selected.values()].join(' / ');
    compare.disabled = selected.size < 2;
    compare.querySelector('b').textContent = selected.size;
  }
  for (const box of picks) box.addEventListener('change', () => {
    if (box.checked) selected.set(box.value, box.dataset.pick);
    else selected.delete(box.value);
    paint();
  });
  tray.querySelector('[data-clear]').addEventListener('click', () => { selected.clear(); paint(); });
  compare.addEventListener('click', () => {
    const params = new URLSearchParams();
    for (const key of selected.keys()) params.append('item', key);
    location.href = '/gallery/compare?' + params;
  });
  paint();
})();
