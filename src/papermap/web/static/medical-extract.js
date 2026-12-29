(() => {
  const root = document.querySelector("#medical-extract");
  const el = (selector, node = root) => node.querySelector(selector);
  const all = (selector, node = root) => Array.from(node.querySelectorAll(selector));
  const template = JSON.parse(el("#me-template-data").textContent);
  const version = {template_id:template.id, template_version:template.version};
  const maxPapers = Number(root.dataset.maxPapers);
  const papers = () => all(".me-paper");
  let busy = false, stop = false, state = "";
  function openSheet(ids, key) {
    const params = new URLSearchParams({template:key});
    if (ids.length) params.set("ids", ids.join(","));
    location.href = "/medical-extract?" + params;
  }
  function openTemplate(key) {
    openSheet(papers().map(p => p.dataset.pid), key);
  }
  el("#me-template").onchange = e => openTemplate(e.target.value);
  all("[data-close]").forEach(b => b.onclick = () => b.closest("dialog").close());

  // Preserve selections across searches and pages. Changes apply only on explicit submission.
  const selected = new Set(papers().map(p => Number(p.dataset.pid)));
  const picker = el("#me-picker"), options = el("#me-options"), search = el("#me-search");
  let offset = 0, request = 0, timer;
  function countSelected() {
    el("#me-picked").textContent = selected.size;
    el("[data-apply]").disabled = !selected.size || busy;
    el("#me-picker-msg").textContent = selected.size >= maxPapers ? t("请选择 1 至 32 篇论文。") : "";
    all("input", options).forEach(input => {
      input.checked = selected.has(Number(input.value));
      input.disabled = !input.checked && selected.size >= maxPapers;
    });
  }
  async function find(nextOffset) {
    const id = ++request;
    offset = nextOffset;
    const params = new URLSearchParams({q:search.value.trim(), offset});
    try {
      const response = await fetch("/api/medical-extract/papers?" + params);
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (id !== request) return;
      options.replaceChildren();
      el("[data-prev]").disabled = !offset;
      el("[data-next]").disabled = !data.more;
      if (!data.papers.length) options.textContent = t("没有符合当前条件的文献。");
      for (const paper of data.papers) {
        const label = document.createElement("label"), input = document.createElement("input");
        input.type = "checkbox";
        input.value = paper.id;
        input.onchange = () => {
          if (input.checked) selected.add(paper.id); else selected.delete(paper.id);
          countSelected();
        };
        label.append(input, ["#" + paper.id, paper.year, paper.title || paper.doi].filter(Boolean).join(" · "));
        options.append(label);
      }
      countSelected();
    } catch (_) {
      if (id === request) options.textContent = t("操作失败");
    }
  }
  search.oninput = () => { clearTimeout(timer); timer = setTimeout(() => find(0), 200); };
  el("[data-prev]").onclick = () => find(Math.max(0, offset - 40));
  el("[data-next]").onclick = () => find(offset + 40);
  el("[data-clear]").onclick = () => { selected.clear(); countSelected(); };
  el("[data-select-page]").onclick = () => {
    for (const input of all("input", options)) {
      if (selected.size >= maxPapers) break;
      selected.add(Number(input.value));
    }
    countSelected();
  };
  el("[data-apply]").onclick = () => openSheet([...selected], template.id);
  picker.ontoggle = () => { if (picker.open && !options.childElementCount && !request) find(0); };
  if (picker.open) find(0);
  countSelected();

  // Keep stable field IDs across edits. A new copy is independently reviewable.
  const fields = el("#me-fields"), definitions = el("#me-definitions"), form = el("form", fields);
  let creating = false;
  function addField(field = {}) {
    const row = el("#me-field").content.firstElementChild.cloneNode(true);
    row.dataset.id = field.id || "";
    const locked = field.id && !/^[a-f0-9]{32}$/.test(field.id);
    for (const input of all("input", row)) {
      input.value = locked && input.name === "name" ? t(field.name) : (field[input.name] || "");
    }
    el("input", row).readOnly = !!locked;
    const remove = el("button", row);
    remove.hidden = !!field.id;
    remove.onclick = () => { row.remove(); el("[data-add]").disabled = false; };
    definitions.append(row);
    el("[data-add]").disabled = definitions.childElementCount >= Number(root.dataset.maxFields);
    return row;
  }
  function editTemplate(create) {
    creating = create;
    form.elements.title.value = create ? "" : template.name;
    definitions.replaceChildren();
    if (create) addField(); else template.fields.forEach(addField);
    el("[data-copy]").hidden = create;
    el("[role=status]", fields).textContent = "";
    fields.showModal();
    fields.scrollTop = 0;
    form.elements.title.focus();
  }
  el("[data-template-new]").onclick = () => editTemplate(true);
  el("[data-template-edit]").onclick = () => editTemplate(false);
  el("[data-add]").onclick = () => el("input", addField()).focus();
  async function post(dialog, action, data) {
    const message = el("[role=status]", dialog);
    const buttons = all("button:not([disabled])", dialog);
    buttons.forEach(b => b.disabled = true);
    dialog.oncancel = e => e.preventDefault();
    message.textContent = "";
    try {
      const result = await pmApi("/api/medical-extract/" + action, data);
      if (result.ok) return result;
      message.textContent = result.message || t("操作失败");
    } catch (_) {
      message.textContent = t("操作失败");
    } finally {
      buttons.forEach(b => b.disabled = false);
      dialog.oncancel = null;
    }
  }
  async function saveTemplate(copy) {
    if (!form.reportValidity()) return;
    const payload = all(".me-definition", definitions).map(row => {
      const id = row.dataset.id;
      const field = {id:copy && /^[a-f0-9]{32}$/.test(id) ? "" : id};
      for (const input of all("input", row)) field[input.name] = input.value;
      return field;
    });
    const result = await post(fields, "template", {
      ...(copy ? {} : version), name:form.elements.title.value, fields:payload
    });
    if (result) openTemplate(result.id);
  }
  el("[data-copy]").onclick = () => saveTemplate(true);
  form.onsubmit = e => { e.preventDefault(); saveTemplate(creating); };
  if (!el("#me-sheet")) return;
  const checks = JSON.parse(el("#me-check-labels").textContent);

  function filter(key) {
    state = key;
    all("[data-filter]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.filter === key)));
    for (const paper of papers()) {
      for (const row of all(".me-cell", paper)) row.hidden = !!key && row.dataset.state !== key;
      paper.hidden = !el(".me-cell:not([hidden])", paper);
      if (key && !paper.hidden) paper.open = true;
    }
  }
  const status = el("#me-status");
  async function update() {
    try {
      const response = await fetch(location.href, {cache:"no-store"});
      if (!response.ok) throw new Error();
      const doc = new DOMParser().parseFromString(await response.text(), "text/html");
      if (el("#medical-extract", doc).dataset.version !== root.dataset.version) throw new Error();
      const open = new Set(papers().filter(p => p.open).map(p => p.dataset.pid));
      el("#me-sheet").replaceWith(el("#me-sheet", doc));
      papers().forEach(p => p.open = open.has(p.dataset.pid));
      filter(state);
      plan();
    } catch (_) {
      status.textContent = t("请刷新页面后重试。");
    }
  }
  const editor = el("#me-editor"), review = el("form", editor), inputs = review.elements;
  let current, cell;
  function sourceChanged() {
    const pdf = inputs.source.value === "pdf";
    inputs.page.required = pdf;
    inputs.page.parentElement.hidden = !pdf;
    el("#me-page").hidden = !pdf;
    el("#me-page").href = "/reader/" + current.dataset.pid + "?page=" + (inputs.page.valueAsNumber || 1);
    el(".me-context", editor).hidden = pdf;
    el("button[type=submit]", editor).disabled = !current.dataset[inputs.source.value];
  }
  inputs.source.onchange = inputs.page.oninput = sourceChanged;
  function editCell(row) {
    cell = row;
    current = row.closest(".me-paper");
    const f = template.fields.find(f => f.id === row.dataset.field);
    el("h3", editor).textContent = el(".me-field", row).textContent + " · #" + current.dataset.pid;
    el("#me-explanation").textContent = [f.definition, f.timepoint, f.unit].filter(Boolean).join(" · ");
    for (const option of inputs.source.options) option.disabled = !current.dataset[option.value];
    inputs.source.value = current.dataset[row.dataset.source] ? row.dataset.source :
      (current.dataset.pdf ? "pdf" : "abstract");
    inputs.page.value = row.dataset.page || 1;
    inputs.value.value = el(".me-value", row).textContent;
    inputs.exhibit.value = el(".me-exhibit", row)?.textContent || "";
    inputs.quote.value = el("blockquote", row)?.textContent || "";
    el(".me-context", editor).textContent = el(".me-abstract p", current)?.textContent || "";
    const history = el("#me-history");
    history.open = false;
    history.hidden = row.dataset.history !== "1";
    el("div", history).replaceChildren();
    el("[role=status]", editor).textContent = row.dataset.state === "stale" ? t("请对照当前原文和定义重新核对。") : "";
    sourceChanged();
    editor.showModal();
    editor.scrollTop = 0;
  }
  el("#me-history").ontoggle = async e => {
    if (!e.target.open) return;
    const before = cell, box = el("div", e.target);
    const params = new URLSearchParams({paper_id:current.dataset.pid, template:template.id, field:cell.dataset.field});
    try {
      const response = await fetch("/api/medical-extract/history?" + params);
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (cell !== before) return;
      box.replaceChildren();
      for (const entry of data.history) {
        const p = document.createElement("p"), title = document.createElement("strong");
        title.textContent = [entry.value, t(checks[entry.status]), entry.assisted_by || t("人工核对"),
          entry.batch_id && "#" + entry.batch_id.slice(0, 8), entry.undone_at && t("已撤销")].filter(Boolean).join(" · ");
        const f = entry.field;
        const source = entry.source === "pdf" ? ["PDF", entry.page].filter(Boolean).join(" ") : t("摘要");
        p.append(title, "\n", [entry.updated_at, "v" + entry.template_version, f.name, f.definition, f.timepoint, f.unit,
          source, entry.exhibit, entry.revision.slice(0, 10)].filter(Boolean).join(" · "), "\n", entry.quote);
        box.append(p);
      }
    } catch (_) {
      if (cell === before) box.textContent = t("操作失败");
    }
  };
  review.onsubmit = async e => {
    e.preventDefault();
    const source = inputs.source.value;
    const data = {...version, paper_id:Number(current.dataset.pid), field_id:cell.dataset.field,
      version:Number(cell.dataset.version), source, revision:current.dataset[source], confirm:true,
      page:source === "pdf" ? inputs.page.valueAsNumber : null, value:inputs.value.value,
      quote:inputs.quote.value, exhibit:inputs.exhibit.value};
    if (await post(editor, "confirm", data)) {
      editor.close();
      await update();
    }
  };
  root.addEventListener("click", e => {
    const button = e.target.closest("button");
    if (!button) return;
    if (button.hasAttribute("data-review") && !busy) editCell(button.closest(".me-cell"));
    if (button.hasAttribute("data-filter")) filter(button.dataset.filter);
    if (button.hasAttribute("data-undo") && !busy) undoBatch(button);
  });

  const run = el("[data-extract]"), source = el("#me-source"), recheck = el("#me-recheck");
  function plan() {
    const queue = [];
    for (const p of papers()) {
      const kind = source.value === "auto" ? (p.dataset.pdf ? "pdf" : "abstract") : source.value;
      const ids = all('.me-cell[data-version="0"]', p)
        .filter(row => recheck.checked || !row.dataset.checked.split(",").includes(kind)).map(row => row.dataset.field);
      if (p.dataset[kind] && ids.length) {
        queue.push({...version, paper_id:Number(p.dataset.pid), source:kind, revision:p.dataset[kind],
          approve:true, model:root.dataset.model, recheck:recheck.checked, field_ids:ids});
      }
    }
    run.textContent = t("只补空项") + " · " + queue.length;
    run.disabled = busy || !queue.length;
    return queue;
  }
  function setBusy(value) {
    busy = value;
    for (const control of all("#me-source, #me-recheck, #me-template, [data-template-new], [data-template-edit], [data-undo]"))
      control.disabled = value;
    el("[data-stop]").hidden = !value;
    el("[data-stop]").disabled = false;
    countSelected();
    plan();
  }
  async function undoBatch(button) {
    const label = el("span", button.parentElement).textContent.trim();
    if (!await pmConfirm(label + "\n\n" + t("撤销本批提取？保留人工确认、其他批次和修订记录。已用额度不会退回。"))) return;
    setBusy(true);
    try {
      const result = await pmApi("/api/medical-extract/undo", {...version, batch_id:button.dataset.undo,
        last_id:Number(button.dataset.lastId), confirm:true});
      status.textContent = result.ok ? t("已撤销") + " · #" + button.dataset.undo.slice(0, 8) :
        result.message || t("操作失败");
      await update();
    } catch (_) {
      status.textContent = t("提交结果未知，请刷新本页查看。");
    } finally {
      setBusy(false);
    }
  }
  recheck.onchange = source.onchange = plan;
  el("[data-stop]").onclick = e => { stop = true; e.target.disabled = true; };
  run.onclick = async () => {
    const queue = plan();
    const summary = [root.dataset.model];
    if (recheck.checked) summary.push(t("同时重查未找到的字段"));
    for (const kind of ["pdf", "abstract"]) {
      const ids = queue.filter(item => item.source === kind)
        .map(item => "#" + item.paper_id + " (" + t("字段") + " × " + item.field_ids.length + ")");
      if (ids.length) summary.push((kind === "pdf" ? "PDF" : t("摘要")) + " × " + ids.length + " · " + ids.join(", "));
    }
    if (!queue.length || busy || !(await pmConfirm(summary.join("\n") + "\n\n" +
        t("将以上原文和字段定义发送给已配置的模型，可能产生费用。候选取值须人工核对，未找到的字段也会记录。继续吗？")))) return;
    stop = false;
    recheck.checked = false;
    setBusy(true);
    const partial = [], invalid = [];
    let done = 0, saved = 0, missing = 0, skipped = 0, cost = 0, error = "", batch = "";
    try {
      for (const item of queue) {
        if (stop) break;
        status.textContent = t("正在提取候选结果…") + " " + (done+1) + "/" + queue.length + " · #" + item.paper_id;
        if (batch) item.batch_id = batch;
        const result = await pmApi("/api/medical-extract/extract", item);
        if (!result.ok) { error = "#" + item.paper_id + " " + (result.message || t("操作失败")); break; }
        if (result.batch_id) batch = result.batch_id;
        done++;
        saved += result.saved;
        missing += result.not_found;
        skipped += result.skipped;
        if (result.invalid) invalid.push("#" + item.paper_id);
        else if (result.partial) partial.push("#" + item.paper_id);
        cost += result.cost || 0;
      }
    } catch (_) {
      error = t("操作失败");
    } finally {
      status.textContent = [done + "/" + queue.length, t("待核对") + " +" + saved,
        missing ? t("已查未找到") + " +" + missing : "", batch ? "#" + batch.slice(0, 8) : "",
        skipped ? t("已跳过无效或重复结果") + " " + skipped : "", cost ? "$" + cost.toFixed(4) : "",
        invalid.length ? t("模型结果无效") + " " + invalid.join(", ") : "",
        partial.length ? t("已达到模型输入上限，仅处理了部分原文。") + " " + partial.join(", ") : "", error].filter(Boolean).join(" · ");
      await update();
      setBusy(false);
    }
  };
  plan();
})();
