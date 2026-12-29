(() => {
  const root = document.getElementById("medical-triage");
  if (!root) return;
  const find = selector => root.querySelector(selector);
  const all = selector => Array.from(root.querySelectorAll(selector));
  const live = find("#mt-feedback");
  const context = {lens: Number(root.dataset.lens), sig: root.dataset.sig};
  const page = all("tr[data-id]"), drafts = new Map();
  const detail = find("#mt-detail"), plan = find("#mt-plan");
  const receipt = "pm-triage-result";
  let index = 0, busy = false, preview;
  try {
    live.textContent = sessionStorage.getItem(receipt) || "";
    sessionStorage.removeItem(receipt);
  } catch { /* Embedded storage is optional. */ }

  for (const panel of all(".mt-panel")) {
    if (location.hash === "#" + panel.id) panel.open = true;
    for (const link of all('a[href="#' + panel.id + '"]')) link.onclick = () => { panel.open = true; };
  }

  function refresh(message) {
    drafts.clear();
    live.textContent = message;
    try { sessionStorage.setItem(receipt, message); } catch { /* The page also shows the new counts. */ }
    location.reload();
  }

  async function send(button, path, body, success) {
    if (busy) return;
    busy = button.disabled = true;
    try {
      const result = await pmApi("/api/medical-triage/" + path, {...context, ...body});
      if (result.ok) success(result);
      else {
        plan?.close();
        live.textContent = result.message || t("操作失败，请刷新后重试。");
      }
    } catch {
      plan?.close();
      live.textContent = t("提交结果未知，请刷新本页查看。");
      window.pmToast?.(live.textContent);
    } finally {
      busy = button.disabled = false;
    }
  }

  for (const button of all("[data-undo]")) button.onclick = async () => {
    if (busy || drafts.size) {
      window.pmToast?.(t("请先保存或清空暂存判断。"));
      return;
    }
    if (!await pmConfirm(t("撤销本批判断？之后改过的记录将跳过。"))) return;
    send(button, "undo", {batch: Number(button.dataset.undo), confirm: true}, result => {
      refresh(t("已恢复 {n} 篇，跳过 {s} 篇。").replace("{n}", result.updated).replace("{s}", result.skipped));
    });
  };
  for (const button of all("[data-copy]")) button.onclick = async () => {
    try {
      await navigator.clipboard.writeText(button.dataset.copy);
      find("#mt-copied").textContent = t("已复制");
    } catch {
      const text = document.createElement("textarea");
      text.readOnly = true;
      text.value = button.dataset.copy;
      find("#mt-copied").replaceChildren(text);
      text.select();
    }
  };
  for (const link of all("[data-view-key]")) link.onclick = event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const view = link.dataset.viewKey;
    root.dataset.view = find('[name="view"]').value = view;
    all("[data-view-key]").forEach(a => a.removeAttribute("aria-current"));
    link.setAttribute("aria-current", "page");
    for (const a of all('a[href^="?"]:not([data-view-key])')) {
      const url = new URL(a.href);
      url.searchParams.set("view", view);
      a.href = url;
    }
    history.replaceState(null, "", link.href);
  };
  if (!page.length) return;

  const labels = {include: t("纳入"), exclude: t("排除"), undecided: t("待定"), pending: t("未判断")};
  const select = find("#mt-all"), previewButton = find("#mt-preview");
  const checkboxes = all(".mt-select");
  const selected = () => page.filter((row, i) => checkboxes[i].checked);
  window.addEventListener("beforeunload", e => {
    if (drafts.size) { e.preventDefault(); e.returnValue = ""; }
  });

  function update() {
    const count = selected().length;
    select.checked = count === page.length;
    select.indeterminate = count > 0 && count < page.length;
    find("#mt-count").textContent = count;
    all("#mt-bulk button").forEach(button => button.disabled = !count);
    find("#mt-clear").disabled = !drafts.size;
    previewButton.disabled = !drafts.size;
    find("#mt-total").textContent = drafts.size;
    for (const row of page) {
      const decision = drafts.get(row);
      row.classList.toggle("mt-staged", !!decision);
      row.querySelector(".mt-draft").textContent = decision ? " → " + labels[decision] : "";
      row.querySelectorAll("[data-choice]").forEach(b => b.setAttribute("aria-pressed", b.dataset.choice === decision));
    }
    detail.querySelector(".mt-draft").textContent = page[index].querySelector(".mt-draft").textContent;
  }

  function move(next, scroll = true) {
    index = Math.max(0, Math.min(next, page.length - 1));
    const row = page[index];
    page.forEach(p => p.classList.toggle("mt-active", p === row));
    if (detail.open) {
      find("#mt-index").textContent = (index + 1) + " / " + page.length;
      find("#mt-prev").disabled = index === 0;
      find("#mt-next").disabled = index + 1 === page.length;
      detail.querySelector("article").replaceChildren(row.querySelector("template").content.cloneNode(true));
      detail.querySelector(".mt-draft").textContent = row.querySelector(".mt-draft").textContent;
      detail.scrollTop = 0;
    } else if (scroll) row.scrollIntoView({block: "nearest"});
  }

  function stage(choice) {
    if (busy) return;
    const row = page[index];
    if (drafts.get(row) === choice) drafts.delete(row);
    else drafts.set(row, choice);
    update();
    if (detail.open || root.dataset.view === "titles") move(index + 1);
  }

  page.forEach((row, pos) => {
    row.addEventListener("click", event => {
      move(pos, false);
      if (event.target.closest(".mt-title")) { detail.showModal(); move(pos); }
      const button = event.target.closest("[data-choice]");
      if (button) stage(button.dataset.choice);
    });
  });
  select.onchange = () => { checkboxes.forEach(c => c.checked = select.checked); update(); };
  checkboxes.forEach(c => c.onchange = update);
  for (const button of all("#mt-bulk button")) button.onclick = () => {
    if (busy) return;
    for (const row of selected()) drafts.set(row, button.dataset.choice);
    select.checked = false;
    select.onchange();
  };
  find("#mt-clear").onclick = () => { if (!busy) { drafts.clear(); update(); } };
  find("#mt-prev").onclick = () => move(index - 1);
  find("#mt-next").onclick = () => move(index + 1);
  for (const b of all("#mt-detail [data-choice]")) b.onclick = () => stage(b.dataset.choice);
  for (const b of all("[data-close]")) b.onclick = () => b.closest("dialog").close();
  detail.onclose = () => move(index);
  document.addEventListener("keydown", e => {
    if (e.defaultPrevented || busy || e.isComposing || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || plan.open ||
        e.target.closest("input,textarea,select,[contenteditable=true]") ||
        document.querySelector('dialog[open]:not(#mt-detail),[aria-modal=true]:not([hidden]):not(dialog)')) return;
    const key = e.key.toLowerCase();
    if (key === "j" || key === "k") move(index + (key === "j" ? 1 : -1));
    else if (["i", "e", "u"].includes(key) && !e.repeat) stage(({i:"include", e:"exclude", u:"undecided"})[key]);
    else if (key === "enter" && !e.target.closest("a,button,summary") && !detail.open) {
      detail.showModal();
      move(index);
    } else return;
    e.preventDefault();
  });

  previewButton.onclick = () => {
    const choices = Array.from(drafts, ([row, decision]) => ({id: Number(row.dataset.id), decision}));
    if (!choices.length) return;
    const body = {source: root.dataset.source, choices, note: find("#mt-note").value.trim()};
    send(previewButton, "decide", body, result => {
      preview = {...body, token: result.token, confirm: true};
      find("#mt-plan-note").textContent = body.note || "—";
      plan.querySelector("ol").replaceChildren(...result.items.map(row => {
        const item = document.createElement("li");
        item.textContent = labels[row.old] + (row.old_note ? " (" + row.old_note + ")" : "") +
          " → " + labels[row.decision] + " · " + row.title;
        return item;
      }));
      plan.showModal();
    });
  };
  const commit = find("#mt-commit");
  commit.onclick = () => send(commit, "decide", preview, result => {
    refresh(t("已保存 {n} 篇判断，批次 #{id}。").replace("{n}", result.updated).replace("{id}", result.batch));
  });
  move(0, false);
  update();
})();
