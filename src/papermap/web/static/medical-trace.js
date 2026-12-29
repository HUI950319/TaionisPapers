(() => {
  const root = document.getElementById("medical-trace");
  const search = root.querySelector("#mtc-filter");
  if (!search) return;
  const claims = [...root.querySelectorAll("[data-claim]")];
  const status = root.querySelector("#mtc-status");
  search.oninput = () => {
    const q = search.value.trim().toLowerCase();
    let count = 0;
    for (const link of claims) {
      link.hidden = !link.textContent.toLowerCase().includes(q) && !link.dataset.numbers.split(",").includes(q);
      if (!link.hidden) count++;
    }
    root.querySelector("#mtc-count").textContent = count;
  };
  // Keep the scroll position and local filter when moving between co-citations.
  let pending;
  root.addEventListener("click", async e => {
    const link = e.target.closest("a[data-claim], a[data-number]");
    if (!link || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || e.button) return;
    e.preventDefault();
    pending?.abort();
    const task = pending = new AbortController();
    const panel = root.querySelector("#mtc-review");
    status.textContent = t("正在核对原文…");
    panel.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(link.href, {cache:"no-store", signal:task.signal});
      if (!response.ok) throw new Error();
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const next = page.querySelector("#mtc-review");
      if (task !== pending) return;
      if (!next) throw new Error();
      panel.replaceWith(next);
      for (const row of claims) {
        if (row.dataset.claim === next.dataset.current) row.setAttribute("aria-current", "true");
        else row.removeAttribute("aria-current");
      }
      history.replaceState(null, "", link.href);
      if (next.getBoundingClientRect().top < 0 || next.getBoundingClientRect().top > innerHeight / 2) {
        next.scrollIntoView({block:"start"});
      }
      status.textContent = "";
    } catch (_) {
      if (task !== pending) return;
      status.textContent = t("请刷新页面后重试。");
      panel.removeAttribute("aria-busy");
    }
  });
})();
