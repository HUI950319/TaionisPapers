(() => {
  const root = document.getElementById("med-today");
  if (!root) return;
  const notice = document.getElementById("today-status");
  let live = document.getElementById("today-live"), timer, pending = false, version = 0;
  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(refresh, live.dataset.busy === "1" ? 4000 : 30000);
  }
  async function refresh() {
    if (!root.isConnected) return;
    if (pending || document.hidden) return schedule();
    const seq = ++version;
    try {
      const response = await fetch("/today", {cache: "no-store"});
      if (!response.ok) throw new Error();
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const next = page.getElementById("today-live");
      if (!next || page.body.dataset.csrf !== document.body.dataset.csrf) throw new Error();
      if (seq !== version) return;
      const active = document.activeElement;
      const index = [...live.querySelectorAll("a,button")].indexOf(active);
      live.replaceWith(next);
      live = next;
      root.querySelector("time").textContent = page.querySelector("#med-today time").textContent;
      const target = live.querySelectorAll("a,button")[index];
      if (target && target.outerHTML === active.outerHTML) target.focus({preventScroll:true});
      if (notice.dataset.offline) {
        notice.textContent = "";
        delete notice.dataset.offline;
      }
    } catch {
      notice.textContent = t("进度刷新失败，请检查连接或重新打开首页。");
      notice.dataset.offline = "1";
    } finally { schedule(); }
  }
  root.addEventListener("click", async event => {
    const b = event.target.closest("button[data-resume],button[data-pause]");
    if (!b || pending || b.disabled) return;
    const pause = b.hasAttribute("data-pause");
    const lens = Number(pause ? b.dataset.pause : b.dataset.resume);
    const body = {lens, csrf: document.body.dataset.csrf, token: live.dataset.token};
    if (!pause && !confirm(t("将按视角向当前模型发送题名、摘要和筛选条件，仅补缺失评分，受今日复筛额度限制。预计篇次") + " " + b.dataset.count)) return;
    ++version;
    pending = true;
    b.disabled = true;
    delete notice.dataset.offline;
    try {
      const response = await fetch("/api/today/" + (pause ? "pause" : "resume"), {
        method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(body)
      });
      const result = await response.json();
      notice.textContent = result.ok ? (pause ? t("已请求暂停，当前批次结束后生效。") :
        t("已安排补评篇次") + " " + result.started) : (result.message || t("队列已变化，请核对后重试。"));
    } catch { notice.textContent = t("操作结果未知，请先核对进度。"); }
    finally {
      pending = false;
      await refresh();
    }
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
  schedule();
})();
