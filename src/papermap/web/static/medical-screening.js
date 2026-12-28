(() => {
  const root = document.getElementById("medical-screen");
  if (!root?.dataset.lens) return;
  const lens = Number(root.dataset.lens), sig = root.dataset.sig;
  const dirty = new Set();
  async function post(action, data) {
    const response = await fetch("/api/tracking/medical/" + action, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({...data, csrf: document.body.dataset.csrf, lens, sig})
    });
    const result = await response.json();
    if (!result.ok) throw new Error(result.message || t("请刷新页面后重试。"));
    return result;
  }
  function refresh(status) {
    if (dirty.size) status.textContent = t("已保存。完成其他修改后刷新查看结果。");
    else location.reload();
  }
  for (const form of root.querySelectorAll(".med-review")) {
    form.addEventListener("input", () => dirty.add(form));
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const button = form.querySelector("button"), status = form.querySelector('[role="status"]');
      if (button.disabled) return;
      button.disabled = true;
      try {
        await post("review", {...Object.fromEntries(new FormData(form)), candidate:Number(form.dataset.candidate)});
        dirty.delete(form);
        refresh(status);
      } catch (error) { status.textContent = error.message || t("网络错误"); }
      finally { button.disabled = false; }
    });
  }
  const score = document.getElementById("med-score"), live = document.getElementById("med-live");
  score?.addEventListener("click", async () => {
    if (!confirm(t("向已配置的模型发送本批标题、摘要片段和视角信息，更新主题分和医学依据？可能产生费用。"))) return;
    score.disabled = true;
    live.textContent = t("正在打分");
    try {
      const result = await post("score", {ids: score.dataset.ids.split(",").map(Number)});
      if (result.already) { live.textContent = t("该视角正在打分，请稍后重试。"); return; }
      for (;;) {
        await new Promise(resolve => setTimeout(resolve, 1200));
        const response = await fetch("/api/tracking/lenses/" + lens + "/status", {cache:"no-store"});
        if (!response.ok) throw new Error(t("网络错误"));
        const status = await response.json();
        if (!status.running) {
          if (status.error) live.textContent = t("打分中断，请刷新查看失败项。");
          else refresh(live);
          break;
        }
      }
    } catch (error) { live.textContent = error.message || t("网络错误"); }
    finally { score.disabled = false; }
  });
})();
