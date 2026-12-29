(() => {
  const live = document.getElementById("mi-status");
  const buttons = document.querySelectorAll("#medical-identity button[data-action]");
  const notice = "pm-identity-result";
  try {
    live.textContent = sessionStorage.getItem(notice) || "";
    sessionStorage.removeItem(notice);
  } catch { /* Storage is optional in embedded browsers. */ }

  for (const button of buttons) button.onclick = async () => {
    if (button.disabled) return;
    buttons.forEach(b => b.disabled = true);
    try {
      if (!await pmConfirm(button.dataset.confirm)) return;
      const {action, token, batch} = button.dataset;
      const body = action === "verify" ? {} : action === "apply" ? {confirm: true, token}
        : {confirm: true, batch: Number(batch)};
      live.textContent = action === "verify" ? t("正在核验 PMID…") : t("正在处理…");
      const result = await pmApi("/api/tracking/identity/" + action, body);
      if (!result.ok) {
        live.textContent = result.message || t("操作失败，请刷新后重试。");
        return;
      }
      const summary = action === "verify"
        ? t("本次核验 {checked} 篇，未能核验 {failed} 篇。").replace("{checked}", result.checked).replace("{failed}", result.failed)
        : (action === "apply" ? t("已修复 {n} 篇候选。") : t("已撤销 {n} 篇候选的修复。")).replace("{n}", result.updated);
      live.textContent = summary;
      try { sessionStorage.setItem(notice, summary); } catch { /* Counts are also visible after reload. */ }
      location.replace("/tracking/identity");
    } catch {
      live.textContent = t("提交结果未知，请刷新本页查看。");
    } finally {
      buttons.forEach(b => b.disabled = false);
    }
  };
})();
