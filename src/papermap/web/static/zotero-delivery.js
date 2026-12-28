(() => {
  const page = document.querySelector(".zd-page");
  const preview = page.querySelector("#zd-preview");
  if (!preview) return;
  const confirm = page.querySelector("#zd-confirm"), all = page.querySelector("#zd-all");
  const checks = [...page.querySelectorAll("input[name=paper]")];
  const target = page.querySelector("#zd-target"), status = page.querySelector("#zd-status");
  const rows = page.querySelector("#zd-rows"), hint = status.textContent;
  const ids = () => checks.filter(c => c.checked).map(c => Number(c.value));
  let token = "";

  function reset() {
    const n = ids().length;
    all.checked = n === checks.length;
    all.indeterminate = n > 0 && !all.checked;
    page.querySelector("#zd-n").textContent = t("已选择 {n} 篇").replace("{n}", n);
    token = target.textContent = "";
    status.textContent = hint;
    rows.replaceChildren();
    confirm.hidden = true;
    preview.disabled = !n;
  }
  checks.forEach(c => c.onchange = reset);
  all.onchange = () => { checks.forEach(c => c.checked = all.checked); reset(); };
  reset();

  function show(result, sent) {
    target.textContent = result.target.path.join(" › ") + " · " + result.target.key;
    const count = result.rows.filter(r => r.state === (sent ? "saved" : "new")).length;
    status.textContent = (sent ? t("已核对入库 {n} 篇，请查看各条结果。") : t("将新增 {n} 篇，请核对分类和题录。")).replace("{n}", count);
    token = result.token || "";
    confirm.hidden = !token;
    for (const row of result.rows) {
      const box = document.createElement("div"), state = document.createElement("strong");
      const info = document.createElement("small"), item = row.item;
      box.className = "zd-result";
      if (["conflict","uncertain","misfiled"].includes(row.state)) box.dataset.alert = "";
      state.textContent = [row.label, row.reason === "title" ? t("题名") : row.reason, row.key].filter(Boolean).join(" · ");
      const authors = item.creators.map(c => [c.firstName,c.lastName].filter(Boolean).join(" ")).join(", ");
      info.className = "muted";
      info.textContent = [authors,item.itemType,item.publicationTitle,item.date,item.volume,item.issue,item.pages,
        item.DOI && "DOI " + item.DOI,item.extra].filter(Boolean).join(" · ");
      box.append(state, item.title, info);
      rows.append(box);
    }
    target.scrollIntoView({block:"nearest"});
  }

  async function run(send) {
    const body = {ids:ids()};
    if (send) {
      if (!token || !(await pmConfirm(t("确认将预览中的新题录写入以下 Zotero 分类？") + "\n" + target.textContent))) return;
      Object.assign(body, {token, confirmed:true});
    }
    reset();
    for (const el of [preview,all,...checks]) el.disabled = true;
    status.textContent = send ? t("正在复查、写入并回读…") : t("正在核对本地文库…");
    try {
      const result = await pmApi("/api/zotero-delivery/" + (send ? "confirm" : "preview"), body);
      if (result.ok) show(result, send);
      else status.textContent = result.message || t("操作失败");
    } catch {
      status.textContent = send ? t("写入结果待核实，请在 Zotero 中检查，勿重复发送。") : t("网络错误");
    } finally {
      for (const el of [preview,all,...checks]) el.disabled = false;
    }
  }
  preview.onclick = () => run(false);
  confirm.onclick = () => run(true);
})();
