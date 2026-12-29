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
  const batch = document.getElementById("med-batch");
  if (!batch) return;
  const live = document.getElementById("med-live"), stop = document.getElementById("med-stop");
  const buttons = root.querySelectorAll("#med-score, #med-fill, #med-limit, #med-preview, #med-apply");
  const limit = document.getElementById("med-limit"), plan = document.getElementById("med-plan");
  const apply = document.getElementById("med-apply"), preview = document.getElementById("med-preview");
  const query = new URLSearchParams(location.search);
  query.set("tab", batch.dataset.tab);
  const action = "fill?" + query.toString(), statusUrl = "/api/tracking/lenses/" + lens;
  let token;
  function discard() { token = null; plan.hidden = true; }
  limit.addEventListener("input", discard);
  preview.addEventListener("click", async () => {
    if (!limit.reportValidity()) return;
    discard();
    live.textContent = "";
    limit.disabled = preview.disabled = true;
    try {
      const x = await post(action, {limit: Number(limit.value)});
      document.getElementById("med-estimate").textContent = [
        t("可补依据") + " " + x.eligible, t("跳过无摘要") + " " + x.without_abstract,
        t("今日复筛剩余") + " " + (x.remaining ?? t("不限")), t("本次处理") + " " + x.items.length,
        x.model, t("预计") + " " + x.calls + " " +
        (x.subscription ? t("次调用（订阅额度）") : t("次调用") + " ≈ $" + x.cost.toFixed(3))
      ].join(" · ");
      document.getElementById("med-list").replaceChildren(...x.items.map(item => {
        const li = document.createElement("li");
        li.textContent = "#" + item.id + " · " + item.score + "/10 · " + item.title;
        return li;
      }));
      token = x.token;
      plan.hidden = false;
      apply.hidden = !x.items.length;
    } catch (error) { live.textContent = error.message || t("网络错误"); }
    finally { limit.disabled = preview.disabled = false; }
  });
  stop.addEventListener("click", async () => {
    stop.disabled = true;
    try { if (!(await pmApi(statusUrl + "/stop")).ok) stop.disabled = false; }
    catch { live.textContent = t("网络错误"); stop.disabled = false; }
  });
  for (const score of root.querySelectorAll("#med-score, #med-fill, #med-apply")) score.addEventListener("click", () => {
    const across = score === apply, fill = across || score.id === "med-fill";
    if (across && !token) return;
    const message = fill
      ? t("将所选候选的标题、完整摘要、期刊和年份发送给模型？只补依据，保留原评分和人工复核，可能产生费用。")
      : t("将本页未打分候选的标题、完整摘要、期刊、年份、视角信息和近期取舍示例发送给模型打分？可能产生费用。");
    if (!confirm(message)) return;
    const data = across ? {token, limit: Number(limit.value)}
      : {ids: score.dataset.ids.split(",").map(Number), only_missing: fill};
    follow(fill, () => post(across ? action : "score", data));
  });
  async function follow(fill, start) {
    discard();
    buttons.forEach(button => button.disabled = true);
    live.textContent = fill ? t("正在补充依据") : t("正在打分");
    try {
      if (start && (await start()).already) { live.textContent = t("该视角正在打分，请稍后重试。"); return; }
      stop.disabled = false;
      for (;;) {
        const response = await fetch(statusUrl + "/status", {cache:"no-store"});
        if (!response.ok) throw new Error(t("网络错误"));
        const status = await response.json();
        if (!status.running) {
          if (status.error) live.textContent = t("打分中断，请刷新查看失败项。");
          else if (status.limited) live.textContent = t("已达今日复筛上限。刷新可查看已完成的部分。");
          else refresh(live);
          break;
        }
        stop.hidden = false;
        stop.disabled = stop.disabled || status.stop;
        live.textContent = (fill ? t("正在补充依据") : t("正在打分")) + " " + status.done + "/" + status.total;
        await new Promise(resolve => setTimeout(resolve, 1200));
      }
    } catch (error) { live.textContent = error.message || t("网络错误"); }
    finally { stop.hidden = true; buttons.forEach(button => button.disabled = false); }
  }
  if (batch.dataset.filling === "1") follow(true);
})();
