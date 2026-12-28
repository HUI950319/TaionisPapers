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
    const out = dialog.open ? error : status;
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
  function filter(key) {
    for (const button of root.querySelectorAll("[data-filter]")) {
      button.setAttribute("aria-pressed", String(button.dataset.filter === key));
    }
    for (const article of root.querySelectorAll("article[data-state]")) {
      article.hidden = !!key && article.dataset.state !== key;
    }
  }
  root.addEventListener("click", e => {
    const button = e.target.closest("button");
    if (!button || busy) return;
    if (button.hasAttribute("data-filter")) filter(button.dataset.filter);
    if (button.dataset.search || button.dataset.review) {
      if (dirty) {
        status.textContent = t("方案已修改。请先另存为新版，或刷新页面恢复原方案。");
        status.scrollIntoView({block:"center"});
        return;
      }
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
  if (location.hash === "#mr-history") {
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
  root.querySelector("#mr-export")?.addEventListener("click", async e => {
    const api = window.pywebview?.api;
    if (!api?.save_text) return;
    e.preventDefault();
    const {href, download} = e.currentTarget;
    const response = await fetch(href);
    if (!response.ok) return pmToast(t("操作失败"));
    const path = await api.save_text(download, await response.text());
    if (path) pmToast(t("已保存到 ") + path);
  });
})();
