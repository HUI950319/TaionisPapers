(() => {
  const root = document.querySelector(".med-results");
  const dialog = root.querySelector("#med-editor"), form = dialog.querySelector("form");
  const source = dialog.querySelector("#med-source"), choices = dialog.querySelector("select");
  const problem = dialog.querySelector("#med-problem");
  let current, saving = false;

  function updatePage() {
    source.href = "/reader/" + current.paper.dataset.pid + "?page=" + (Number(form.elements.page.value) || 1);
  }
  form.elements.page.addEventListener("input", updatePage);
  choices.addEventListener("change", () => {
    const option = choices.selectedOptions[0];
    if (!option.dataset.quote) return;
    form.elements.page.value = option.dataset.page;
    form.elements.quote.value = option.dataset.quote;
    updatePage();
  });

  function edit(paper, row = {}, preview = null) {
    current = {paper, row, preview};
    form.reset();
    problem.textContent = "";
    dialog.querySelector("h3").textContent = paper.querySelector(".med-title").textContent;
    dialog.querySelector("#med-stale").hidden = row.state !== "stale";
    choices.length = 1;
    choices.append(paper.querySelector("template").content.cloneNode(true));
    choices.parentElement.hidden = choices.length === 1;
    for (const input of form.querySelectorAll("[name]")) input.value = row[input.name] ?? "";
    updatePage();
    dialog.showModal();
    dialog.scrollTop = 0;
  }
  dialog.querySelector("[data-close]").onclick = () => dialog.close();
  dialog.addEventListener("cancel", e => { if (saving) e.preventDefault(); });

  async function extract(paper, button) {
    const prompt = t("将把本篇 PDF 的可提取文字发送到已配置的模型，可能产生费用。候选结果只在本页预览，保存前请逐条核对。继续吗？");
    if (!(await pmConfirm(prompt))) return;
    const output = paper.querySelector(".med-preview");
    button.disabled = true;
    output.textContent = t("正在提取候选结果…");
    try {
      const result = await pmApi("/api/medical-results/" + paper.dataset.pid + "/extract", {revision:paper.dataset.revision});
      if (!result.ok) {
        output.textContent = result.message || t("操作失败");
        return;
      }
      const info = [result.assisted_by];
      if (result.cost) info.push("$" + result.cost.toFixed(4));
      if (result.skipped) info.push(t("已跳过无效或重复结果") + " " + result.skipped);
      if (result.partial) info.push(t("已达到模型输入上限，仅处理了部分原文。"));
      const count = document.createElement("span");
      count.className = "med-count";
      count.textContent = result.rows.length;
      output.replaceChildren(info.join(" · ") + " · " + t("候选结果（未保存）") + " ", count);
      for (const row of result.rows) {
        const box = document.createElement("div"), label = document.createElement("span");
        box.className = "row";
        label.className = "grow";
        label.textContent = ["PDF " + row.page, row.endpoint, row.cohort, row.exposure, row.model,
          row.subgroup, row.effect, row.ci95].filter(Boolean).join(" · ");
        const review = document.createElement("button");
        review.type = "button";
        review.className = "secondary";
        review.textContent = t("编辑并核对");
        review.onclick = () => edit(paper, {...row, assisted_by:result.assisted_by}, box);
        box.append(label, review);
        output.append(box);
      }
    } catch {
      output.textContent = t("操作失败");
    } finally {
      button.disabled = false;
    }
  }

  root.addEventListener("click", e => {
    const button = e.target.closest("button");
    if (!button) return;
    const paper = button.closest(".med-paper");
    if (button.hasAttribute("data-new")) edit(paper);
    if (button.hasAttribute("data-extract")) extract(paper, button);
    if (button.dataset.edit) {
      const row = JSON.parse(button.dataset.edit);
      edit(root.querySelector('[data-pid="' + row.paper_id + '"]'), row);
    }
  });

  form.addEventListener("submit", async e => {
    e.preventDefault();
    if (saving) return;
    const {row, paper, preview} = current;
    const values = Object.fromEntries(new FormData(form));
    values.page = Number(values.page);
    if (values.methods_page) values.methods_page = Number(values.methods_page);
    values.confirmed = e.submitter?.value === "confirm";
    values.revision = paper.dataset.revision;
    values.assisted_by = row.assisted_by || "";
    if (row.id) Object.assign(values, {id:row.id, version:row.version});
    saving = true;
    problem.textContent = "";
    for (const button of form.querySelectorAll("button")) button.disabled = true;
    try {
      const saved = await pmApi("/api/medical-results/" + paper.dataset.pid + "/save", values);
      if (!saved.ok) {
        problem.textContent = saved.message || t("操作失败");
        return;
      }
      dialog.close();
      if (preview?.isConnected) {
        const output = preview.parentElement;
        preview.remove();
        output.querySelector(".med-count").textContent = output.querySelectorAll(".row").length;
      }
      // Only refresh the saved table. Keep all other unsaved previews on screen.
      const html = await (await fetch(location.href, {cache:"no-store"})).text();
      const updated = new DOMParser().parseFromString(html, "text/html");
      const table = updated.querySelector("#med-saved");
      if (!table) throw new Error();
      root.querySelector("#med-saved").replaceWith(table);
      pmToast(t("已保存"));
    } catch {
      if (dialog.open) problem.textContent = t("操作失败");
      else pmToast(t("已保存，请刷新页面查看。"));
    } finally {
      saving = false;
      for (const button of form.querySelectorAll("button")) button.disabled = false;
    }
  });

  root.addEventListener("submit", async e => {
    const review = e.target.closest("form[data-overlap]");
    if (!review) return;
    e.preventDefault();
    const {a, b, context, version} = review.dataset;
    const pair = review.closest(".med-pair"), verdict = pair.querySelector("[data-verdict]");
    const status = review.querySelector('[role="status"]');
    const payload = Object.fromEntries(new FormData(review));
    const label = review.elements.decision.selectedOptions[0].textContent;
    status.textContent = "";
    for (const input of review.elements) input.disabled = true;
    try {
      const result = await pmApi("/api/medical-results/overlap",
        {...payload, a:Number(a), b:Number(b), context, version:Number(version)});
      if (!result.ok) {
        status.textContent = result.message || t("操作失败");
        return;
      }
      review.dataset.version = result.version;
      pair.querySelector("[data-prior]")?.remove();
      verdict.textContent = label;
      verdict.classList.remove("stale");
      status.textContent = t("已保存");
    } catch {
      status.textContent = t("操作失败");
    } finally {
      for (const input of review.elements) input.disabled = false;
    }
  });

  root.querySelector("#med-csv").addEventListener("click", async e => {
    const api = window.pywebview?.api;
    if (!api?.save_text) return;
    e.preventDefault();
    const response = await fetch(e.currentTarget.href);
    if (!response.ok) return pmToast(t("操作失败"));
    const path = await api.save_text("medical-results.csv", "\uFEFF" + await response.text());
    if (path) pmToast(t("已保存到 ") + path);
  });
})();
