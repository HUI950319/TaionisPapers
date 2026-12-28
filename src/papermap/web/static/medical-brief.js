(() => {
  const root = document.getElementById("medical-updates");
  const check = document.getElementById("mb-check"), auto = document.getElementById("mb-auto");
  const live = document.getElementById("mb-status");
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
