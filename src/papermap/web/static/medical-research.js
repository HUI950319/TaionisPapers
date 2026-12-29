(() => {
  const root = document.getElementById("medical-research"), plan = root.dataset.plan;
  const form = root.querySelector("#mr-plan"), status = root.querySelector("#mr-status");
  const dialog = root.querySelector("#mr-editor"), editor = dialog.querySelector("form");
  const error = editor.querySelector('[role="alert"]');
  let busy = false, current, dirty = false;
  const base = "/api/medical-research/";
  const page = "/medical-research";
  function fields() {
    for (const label of form.querySelectorAll("[data-framework]")) {
      label.hidden = label.dataset.framework !== form.elements.framework.value;
    }
  }
  function state() {
    const include = editor.elements.state.value === "included";
    editor.querySelector("#mr-included").hidden = !include;
    editor.elements.locator.required = editor.elements.quality.required = include;
    editor.elements.note.required = editor.elements.state.value !== "pending";
  }
  function link(id) {
    return page + (id ? "?plan=" + id : "");
  }
  function jump(url) {
    if (location.href === new URL(url, location.href).href) location.reload();
    else if (location.pathname + location.search === url.split("#")[0]) {
      history.replaceState(null, "", url);
      location.reload();
    } else location.href = url;
  }
  async function send(path, body, done) {
    if (busy) return;
    busy = true;
    const out = dialog.open ? error : /\/(enrich|suggest)$/.test(path) ? batchStatus : status;
    out.textContent = t("处理中…");
    const controls = [...root.querySelectorAll("button,select,textarea,input")].filter(e => !e.disabled);
    for (const input of controls) input.disabled = true;
    try {
      const result = await pmApi(base + path, body);
      out.textContent = result.ok ? "" : result.message || t("操作失败");
      if (result.ok) done(result);
    } catch {
      out.textContent = t("操作失败");
    } finally {
      for (const input of controls) input.disabled = false;
      busy = false;
    }
  }
  root.querySelector("#mr-plans").onchange = e => { location.href = link(e.target.value); };
  fields();
  form.elements.framework.onchange = fields;
  form.oninput = () => { dirty = true; };
  form.onsubmit = e => {
    e.preventDefault();
    send("plan", {...Object.fromEntries(new FormData(form)), parent_id:plan ? Number(plan) : null},
         result => jump(link(result.id)));
  };
  root.querySelector("#mr-draft").onclick = async () => {
    if (!form.reportValidity()) return;
    if (!await pmConfirm(t("将把当前调研问题和方案内容发送到已配置的模型，可能产生费用。草案只填入空白字段，请核对后保存。继续吗？"))) return;
    send("draft", {...Object.fromEntries(new FormData(form)), confirmed:true}, result => {
      for (const [key, value] of Object.entries(result.draft)) {
        if (form.elements[key] && !form.elements[key].value.trim()) form.elements[key].value = value;
      }
      dirty = true;
      status.textContent = t("请核对草案后保存方案。");
    });
  };
  const records = [...root.querySelectorAll("article[data-state]")];
  const refine = root.querySelector("#mr-refine"), batchStatus = root.querySelector("#mr-batch-status");
  const actions = [...root.querySelectorAll("[data-action]")];
  const messageKey = "medical-research-" + plan;
  const value = id => root.querySelector("#mr-" + id)?.value || "";
  const checked = row => row.querySelector(".mr-choice input").checked;
  const targets = new Map();
  let stateFilter = "";
  function filter(key = stateFilter) {
    if (!refine) return;
    stateFilter = key;
    for (const button of root.querySelectorAll("[data-filter]")) {
      button.setAttribute("aria-pressed", String(button.dataset.filter === key));
    }
    const batch = value("batch"), tag = value("status-filter"), ai = value("ai-filter");
    const category = value("category"), jcr = value("jcr"), cas = value("cas"), minimum = value("min-if");
    const valid = !root.querySelector("#mr-min-if:invalid");
    for (const row of records) {
      const d = row.dataset;
      row.hidden = !valid || (key && d.state !== key)
        || (batch && !d.batches.split(" ").includes(batch)) || (tag && !d.tags.split(" ").includes(tag))
        || (ai && (ai === "pending" ? !d.suggest : d.ai !== ai))
        || (cas && d.cas !== cas) || (minimum && (!d.if || Number(d.if) < Number(minimum)))
        || ((category || jcr) && !JSON.parse(d.categories).some(([name, quartile]) =>
          (!category || name === category) && (!jcr || quartile === jcr)));
      if (row.hidden) row.querySelector(".mr-choice input").checked = false;
    }
    const visible = records.filter(row => !row.hidden), chosen = visible.filter(checked);
    refine.querySelector("#mr-visible").textContent = t("显示") + " " + visible.length + " / " + records.length
      + " · " + t("已选") + " " + chosen.length;
    for (const button of actions) {
      const {action, limit} = button.dataset;
      const eligible = (chosen.length ? chosen : visible).filter(row => row.dataset[action]);
      const fresh = eligible.filter(row => row.dataset.enrich !== "retry");
      const batch = action === "enrich" && !chosen.length && fresh.length ? fresh : eligible;
      const ids = batch.slice(0, Number(limit)).map(row => Number(row.dataset.id));
      targets.set(action, ids);
      button.disabled = !ids.length;
      button.querySelector("b").textContent = ids.length;
    }
  }
  function clearFilters() {
    refine.querySelectorAll("select,input").forEach(field => { field.value = ""; });
    records.forEach(row => { row.querySelector(".mr-choice input").checked = false; });
    filter("");
  }
  if (refine) {
    filter();
    refine.oninput = () => filter();
    refine.querySelector("#mr-clear").onclick = clearFilters;
    root.addEventListener("change", e => { if (e.target.closest(".mr-choice")) filter(); });
    try {
      batchStatus.textContent = sessionStorage.getItem(messageKey) || "";
      sessionStorage.removeItem(messageKey);
    } catch { /* storage may be unavailable */ }
  }
  root.addEventListener("click", async e => {
    if (e.target.closest("[data-origin]")) root.querySelector("#mr-history").open = true;
    if (e.target.closest("[data-record-link]") && refine) clearFilters();
    const button = e.target.closest("button");
    if (!button || busy) return;
    if (button.hasAttribute("data-filter")) filter(button.dataset.filter);
    if (button.dataset.search || button.dataset.review || button.dataset.action) {
      if (dirty) {
        status.textContent = t("方案已修改。请先另存为新版，或刷新页面恢复原方案。");
        status.scrollIntoView({block:"center"});
        return;
      }
    }
    if (button.dataset.action) {
      const action = button.dataset.action, ids = targets.get(action);
      const prompt = action === "enrich"
        ? t("仅向 PubMed 发送本批 PMID，补全空白字段。标识符冲突时跳过，不覆盖人工复核。继续吗？")
        : t("将研究问题、纳排标准、研究框架、标题和完整摘要发给已配置的模型，可能产生费用。仅保存初筛建议和可核对的摘要原句。继续吗？");
      if (!ids?.length || !await pmConfirm(prompt + "\n#" + ids.join(", #"))) return;
      send(plan + "/" + action, {confirmed:true, ids}, result => {
        const message = t("已更新") + " " + result.updated + " · " + t("已跳过") + " " + result.skipped
          + (action === "enrich" ? " · " + t("标识符冲突") + " " + result.conflicts
             : " · " + t("模型调用或响应校验失败") + " " + result.failed + " · " + t("超出今日额度") + " " + result.limited);
        batchStatus.textContent = message;
        if (result.updated || action === "enrich") {
          try { sessionStorage.setItem(messageKey, message); } catch { /* storage may be unavailable */ }
          jump(link(plan) + "#mr-refine");
        }
      });
    }
    if (button.dataset.search) {
      const {seed, previous, search} = button.dataset;
      send(plan + "/search", {source:search, seed:seed ? Number(seed) : null, previous:previous ? Number(previous) : null}, () => {
        jump(link(plan) + "#mr-history");
      });
    }
    if (button.dataset.review) {
      current = button.dataset;
      const article = button.closest("article");
      const row = JSON.parse(article.querySelector("template").content.textContent);
      editor.querySelector("#mr-title").textContent = article.querySelector("strong").textContent;
      for (const el of editor.querySelectorAll("[name]")) {
        if (el.type === "checkbox") el.checked = row.checks.includes(el.name);
        else el.value = row[el.name];
      }
      state();
      error.textContent = "";
      dialog.showModal();
      dialog.scrollTop = 0;
    }
  });
  if (location.hash === "#mr-history" || location.hash.startsWith("#mr-search-")) {
    const historyPanel = root.querySelector("#mr-history");
    if (historyPanel) historyPanel.open = true;
  }
  editor.elements.state.onchange = state;
  editor.querySelector("#mr-close").onclick = () => dialog.close();
  dialog.oncancel = e => { if (busy) e.preventDefault(); };
  editor.onsubmit = e => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(editor));
    for (const el of editor.querySelectorAll('[type="checkbox"]')) data[el.name] = el.checked;
    send(plan + "/review/" + current.review, {...data, version:Number(current.version)},
         () => jump(link(plan) + "#mr-" + current.review));
  };
  root.querySelector("#mr-scope")?.addEventListener("change", e => {
    const scope = e.target.value;
    for (const anchor of root.querySelectorAll(".mr-exports [data-export]")) {
      anchor.href = page + "/" + plan + "." + anchor.dataset.export + "?scope=" + scope;
      anchor.download = "medical-research-" + plan + "-" + scope + "." + anchor.dataset.export;
    }
  });
  for (const anchor of root.querySelectorAll("[data-export]")) anchor.addEventListener("click", async e => {
    const api = window.pywebview?.api;
    const binary = anchor.dataset.export === "xlsx";
    if (!(binary ? api?.save_data : api?.save_text)) return;
    e.preventDefault();
    const {href, download} = e.currentTarget;
    try {
      const response = await fetch(href);
      if (!response.ok) return pmToast((await response.json()).message || t("操作失败"));
      let path;
      if (binary) {
        const blob = await response.blob();
        const data = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result);
          reader.onerror = reject;
          reader.readAsDataURL(blob);
        });
        path = await api.save_data(download, data);
      } else {
        const bom = anchor.dataset.export === "csv" ? "\uFEFF" : "";
        path = await api.save_text(download, bom + await response.text());
      }
      if (path) pmToast(t("已保存到 ") + path);
    } catch { pmToast(t("操作失败")); }
  });
})();
