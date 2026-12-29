(() => {
  const root = document.getElementById("mw");
  const status = document.getElementById("mw-status");
  const failed = () => { status.textContent = t("操作失败，请刷新后重试。"); status.scrollIntoView(); };
  root.addEventListener("click", async event => {
    const btn = event.target.closest("[data-bind],[data-judge]");
    if (!btn || btn.disabled) return;
    const cell = btn.closest("[data-lens]");
    const context = {lens: Number(cell.dataset.lens), sig: cell.dataset.sig};
    const select = cell.querySelector("select");
    btn.disabled = true;
    try {
      let result;
      if (btn.hasAttribute("data-bind")) {
        result = await pmApi("/api/medical-workspace/project", {...context, project: Number(select.value),
          old: Number(cell.dataset.old), confirm:true});
      } else {
        const decision = select.value;
        const args = {...context, source:root.dataset.source, note:cell.querySelector("input").value,
          choices:[{id:Number(cell.closest("tr").dataset.paper), decision}]};
        const url = "/api/medical-triage/decide";
        const preview = await pmApi(url, args);
        if (!preview.ok) return failed();
        const item = preview.items[0];
        const next = Array.from(select.options).find(o => o.value === decision);
        const last = Array.from(select.options).find(o => o.value === item.old);
        const msg = [cell.dataset.name, item.title, last?.textContent || t("未判断"), item.old_note, "→ " + next.textContent,
                     args.note, t("确认保存") + "?"].join("\n");
        if (!await pmConfirm(msg)) return;
        result = await pmApi(url, {...args, confirm:true, token:preview.token});
      }
      if (result.ok) location.reload();
      else failed();
    } catch { failed(); } finally { btn.disabled = false; }
  });
})();
