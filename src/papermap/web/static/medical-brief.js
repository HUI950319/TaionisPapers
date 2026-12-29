(() => {
  const root = document.getElementById("medical-updates");
  const check = document.getElementById("mb-check"), auto = document.getElementById("mb-auto");
  const live = document.getElementById("mb-status");
  const save = document.getElementById("mb-save");
  const feedback = document.getElementById("mb-feedback");
  const historyPanel = document.getElementById("mb-history");
  if (location.hash === "#mb-history") historyPanel.open = true;
  if (location.hash === "#mb-bindings") document.querySelector("#mb-bindings")?.setAttribute("open", "");
  async function update(button, action, body, panel) {
    button.disabled = true;
    try {
      const result = await pmApi("/api/medical-brief/" + action, body);
      if (!result.ok) throw new Error();
      location.replace("#" + panel);
      location.reload();
    } catch {
      feedback.textContent = t("保存失败");
      button.disabled = false;
    }
  }
  save.onclick = () => update(save, "archive", {period: save.dataset.period}, "mb-history");
  for (const button of historyPanel.querySelectorAll("[data-correct]")) {
    button.onclick = () => update(button, "correct", {version: Number(button.dataset.correct)}, "mb-history");
  }
  for (const form of document.querySelectorAll("#mb-bindings form")) {
    const lens = Number(form.dataset.lens);
    form.onsubmit = event => {
      event.preventDefault();
      const topics = Array.from(form.querySelectorAll("input:checked"), input => input.value);
      update(form.querySelector("button"), "topics", {lens, topics}, "mb-bindings");
    };
    const reset = form.querySelector("button[type=button]");
    if (reset) reset.onclick = () => update(reset, "topics", {lens, topics: null}, "mb-bindings");
  }
  async function follow() {
    live.textContent = t("检查中…");
    for (;;) {
      await new Promise(resolve => setTimeout(resolve, 900));
      const response = await fetch("/api/medical-brief/status", {cache:"no-store"});
      if (!response.ok) throw new Error();
      const state = await response.json();
      if (state.error) throw new Error();
      if (!state.running) { location.reload(); return; }
      live.textContent = t("检查中…") + " " + state.done + " / " + state.total;
    }
  }
  function interrupted() {
    check.disabled = false;
    live.textContent = t("检查中断，请刷新页面核对进度。");
  }
  if (root.dataset.running === "1") follow().catch(interrupted);
  check.onclick = async () => {
    if (!await pmConfirm(t("向 Crossref 发送最多 30 条待检查的论文 DOI？"))) return;
    check.disabled = true;
    try {
      const result = await pmApi("/api/medical-brief/check");
      if (!result.ok) { interrupted(); return; }
      await follow();
    } catch { interrupted(); }
  };
  auto.onchange = async () => {
    const enabled = auto.checked;
    auto.disabled = true;
    try {
      if (enabled && !await pmConfirm(t("允许自动向 Crossref 发送文献库中的主 DOI？每 24 小时最多 30 条，可随时关闭。"))) {
        auto.checked = false;
        return;
      }
      const result = await pmApi("/api/medical-brief/auto", {enabled});
      auto.checked = result.ok ? result.enabled : !enabled;
    } catch {
      auto.checked = !enabled;
      live.textContent = t("保存失败");
    } finally { auto.disabled = false; }
  };
})();
