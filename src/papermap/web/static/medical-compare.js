(() => {
  const root = document.getElementById("medical-compare");
  if (!root) return;
  const find = selector => root.querySelector(selector);
  const all = selector => Array.from(root.querySelectorAll(selector));
  const {lens, sig, watch, scope, url} = root.dataset;
  const common = {lens: Number(lens), sig, watch: Number(watch), scope};
  const editor = all("textarea[data-slot]"), dialog = find("#mc-plan");
  const feedback = find("#mc-feedback"), form = find("#mc-source");
  const result = find("#mc-results");
  let busy = false, plan;

  function visit(version, fragment = "mc-results") {
    history.replaceState(null, "", url + "&version=" + version + "#" + fragment);
    location.reload();
  }

  async function submit(action, body, done) {
    if (busy) return;
    busy = true;
    const controls = all("button, input, textarea, select");
    controls.forEach(e => { e.disabled = true; });
    feedback.textContent = action === "run" ? t("正在试检索，请稍候。") : "";
    try {
      const reply = await pmApi("/api/medical-compare/" + action, {...common, ...body});
      if (reply.ok) {
        feedback.textContent = "";
        done(reply);
      } else {
        feedback.textContent = reply.message || t("操作失败，请刷新后重试。");
      }
    } catch {
      feedback.textContent = t("提交结果未知，请刷新本页查看。");
      window.pmToast?.(feedback.textContent);
    } finally {
      busy = false;
      controls.forEach(e => { e.disabled = false; });
    }
  }

  form.onchange = e => {
    // Ask the server to choose a relevant watch when switching lenses.
    if (e.target.name === "lens") form.elements.watch.disabled = true;
    form.requestSubmit();
  };
  find("#mc-preview").onclick = () => {
    if (busy || dialog.open) return;
    const queries = editor.map(e => e.value);
    submit("preview", {queries}, data => {
      plan = {queries, token: data.token};
      find("#mc-planned").replaceChildren(...data.rows.map(row => {
        const li = document.createElement("li");
        li.textContent = row.query;
        return li;
      }));
      for (const key of ["missing", "conflicts", "skipped", "requests"]) {
        find("#mc-" + key).textContent = data[key];
      }
      for (const key of ["include", "exclude"]) {
        find("#mc-" + key).textContent = data[key].join(", ") || "—";
      }
      find("#mc-range").textContent = data.since + " – " + data.through;
      find("#mc-total").textContent = data.include.length + data.exclude.length;
      dialog.showModal();
    });
  };
  find("#mc-cancel").onclick = () => dialog.close();
  dialog.onclose = () => { plan = null; };
  find("#mc-run").onclick = () => {
    if (busy || !dialog.open || !plan) return;
    const body = {...plan, confirm: true};
    dialog.close();
    submit("run", body, reply => visit(reply.version));
  };
  // Browsers can show a refreshed draft before the app scripts finish loading.
  for (const control of all("[data-mc-init]")) control.disabled = false;
  if (!result) return;

  const version = Number(result.dataset.version);
  find("#mc-history").onchange = e => visit(Number(e.target.value));
  find("#mc-refill").onclick = () => {
    editor.forEach(e => { e.value = ""; });
    for (const item of all("[data-item]")) {
      editor[Number(item.dataset.item)].value = item.querySelector("[data-query]").textContent;
    }
    editor[0].focus();
  };
  for (const button of all("[data-draft], [data-revision]")) button.onclick = async () => {
    if (busy) return;
    const item = button.closest("[data-item]");
    const body = {version, slot: Number(item.dataset.item), confirm: true};
    const create = button.hasAttribute("data-draft");
    let action;
    if (create) {
      body.label = item.querySelector("input").value.trim();
      if (!body.label) {
        item.querySelector("input").focus();
        window.pmToast?.(t("请输入订阅名称，最多 120 个字符。"));
        return;
      }
      action = t("确认另存为停用草稿？原订阅保持不变。") + "\n" + body.label;
    } else {
      body.id = Number(button.dataset.id);
      body.revision = Number(button.dataset.revision);
      body.enabled = button.dataset.enabled === "0";
      action = body.enabled
        ? t("启用这条独立订阅？下次检查将按追踪设置取回文献，原订阅保持不变。")
        : t("停用这条订阅？保留已取回的文献和检查进度。");
    }
    if (!await pmConfirm(action + "\n\n" + item.querySelector("[data-query]").textContent)) return;
    submit(create ? "draft" : "status", body, () => visit(version, item.id));
  };
})();
