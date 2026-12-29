(() => {
  const el = id => document.getElementById("ms-" + id);
  const {state, choices, ids} = JSON.parse(el("data").textContent);
  const tabs = [...el("editor").querySelectorAll("[data-section]")];
  const editor = el("text"), title = el("title"), proposal = el("proposal");
  const scope = {draft: state.draft, version: state.version};
  const endpoint = "/api/medical-manuscript/";
  const refs = {...state.refs};
  let dirty = false, busy = false, suggestion = null;
  let section = state.imported ? "front" : "discussion";
  const node = (type, text, cls) => {
    const item = document.createElement(type);
    item.textContent = text;
    if (cls) item.className = cls;
    return item;
  };
  const status = msg => { el("status").textContent = msg; };
  const available = id => refs[id] || choices[id];
  function changed() {
    dirty = true;
    el("saved").textContent = t("尚未保存");
    proposal.hidden = true;
    suggestion = null;
    status("");
  }
  window.addEventListener("beforeunload", e => {
    if (dirty) { e.preventDefault(); e.returnValue = ""; }
  });
  function openDraft(draft) {
    dirty = false;
    location.assign("/medical-manuscript?draft=" + draft + (ids ? "&ids=" + ids : "") + "#" + section);
  }
  async function run(task) {
    if (busy) return;
    busy = true;
    el("editor").inert = true;
    status(t("正在处理…"));
    try { await task(); }
    catch { status(t("操作失败，请刷新后重试。")); }
    finally { busy = false; el("editor").inert = false; }
  }
  const isSaved = () => {
    if (!dirty && state.draft) return true;
    status(t("请先保存版本。"));
    return false;
  };
  function claims() {
    const rows = [];
    for (const tab of tabs) {
      const key = tab.dataset.section, text = state.sections[key];
      text.split("\n").forEach((line, index) => {
        const ids = new Set(Array.from(line.matchAll(/\[\[R([1-9][0-9]*)\]\]/g), m => m[1]));
        ids.forEach(id => rows.push({key, index, line, id, name: key + "-" + index + "-" + id}));
      });
    }
    return rows;
  }
  function verdict(row) {
    const vote = state.reviews[row.name];
    const ref = available(row.id);
    return ref?.available && vote?.line === row.line && vote.stamp === ref.stamp ? vote : null;
  }
  function tally(rows) {
    el("tally").textContent = rows.filter(r => verdict(r)).length + " / " + rows.length;
  }
  function renderClaims() {
    const rows = claims(), target = el("claims");
    target.replaceChildren();
    tally(rows);
    for (const row of rows) {
      const ref = available(row.id);
      const article = node("article", "", "ms-claim");
      const top = node("div", "", "row");
      const tab = tabs.find(b => b.dataset.section === row.key);
      const locate = node("button", tab.firstChild.textContent.trim() + " · " + (row.index+1) + " · R" + row.id, "secondary");
      locate.onclick = () => {
        show(row.key);
        const start = editor.value.split("\n").slice(0, row.index).reduce((n,s) => n+s.length+1, 0);
        editor.focus();
        editor.setSelectionRange(start, start+row.line.length);
        editor.scrollIntoView({block: "center"});
      };
      top.append(locate, node("span", ref?.available ? t("已定位原句") : t("须重新核对"), ref?.available ? "ms-good" : "ms-warn"));
      if (ref?.paper_id) {
        const link = node("a", "PDF " + ref.page + " ↗");
        link.href = "/reader/" + ref.paper_id + "?page=" + ref.page;
        link.rel = "noopener";
        link.target = "_blank";
        top.append(link);
      }
      const select = el("votes").content.firstElementChild.cloneNode(true);
      select.value = verdict(row)?.vote || "pending";
      select.disabled = !ref?.available;
      select.onchange = () => {
        changed();
        if (select.value === "pending") delete state.reviews[row.name];
        else state.reviews[row.name] = {line: row.line, vote: select.value, stamp: ref.stamp};
        tally(rows);
      };
      top.append(select);
      article.append(top, node("p", row.line));
      if (ref?.quote) {
        const detail = node("details", "");
        detail.append(node("summary", [ref.title || ref.doi, "v" + ref.version, ref.revision.slice(0, 12)].join(" · ")),
                      node("blockquote", ref.quote));
        article.append(detail);
      }
      if (!ref?.available && choices[row.id]?.available) {
        const bind = node("button", t("改用当前依据"), "secondary");
        bind.onclick = async () => {
          const latest = choices[row.id];
          if (!await pmConfirm(t("用以下原文替换本稿中该结果的依据并重核相关论断？") + "\n" + latest.title + "\nPDF " + latest.page + "\n" + latest.quote)) return;
          refs[row.id] = latest;
          rows.filter(other => other.id === row.id).forEach(other => delete state.reviews[other.name]);
          changed();
          renderClaims();
        };
        article.append(bind);
      }
      target.append(article);
    }
  }
  function count() {
    for (const tab of tabs) tab.querySelector("small").textContent = state.sections[tab.dataset.section].length || "";
    el("count").textContent = editor.value.length + " / 100000";
  }
  function show(key) {
    section = key;
    for (const tab of tabs) tab.setAttribute("aria-pressed", String(tab.dataset.section === key));
    editor.value = state.sections[key];
    editor.setAttribute("aria-label", tabs.find(b => b.dataset.section === key).firstChild.textContent);
    proposal.hidden = true;
    suggestion = null;
    count();
  }
  tabs.forEach(tab => tab.onclick = () => show(tab.dataset.section));
  editor.oninput = () => {
    state.sections[section] = editor.value;
    changed();
    count();
    renderClaims();
  };
  title.oninput = changed;
  function insert(text, append = false) {
    if (editor.value.length + text.length > editor.maxLength) return status(t("请检查文稿标题、章节和引用标记。"));
    const pos = append ? editor.value.length : editor.selectionEnd;
    editor.setRangeText(text, pos, pos, "end");
    editor.oninput();
    editor.focus();
  }
  const cards = [...el("candidates").querySelectorAll("[data-rid]")];
  const checked = () => cards.filter(card => card.querySelector("input").checked).map(card => choices[card.dataset.rid]);
  function selection() {
    const n = checked().length;
    el("checked").textContent = n + " / " + cards.length;
    el("compose").disabled = !n;
  }
  cards.forEach(card => {
    card.querySelector("input").onchange = selection;
    const button = card.querySelector("[data-insert]");
    if (button) button.onclick = () => insert("[[R" + card.dataset.rid + "]]");
  });
  el("compose").onclick = () => {
    const lines = checked().map(r => t("关于{endpoint}，研究报告“{quote}”").replace("{endpoint}", () => r.endpoint)
      .replace("{quote}", () => r.quote) + " [[R" + r.id + "]]");
    insert((editor.value.trim() ? "\n" : "") + lines.join("\n"), true);
  };
  function terms(text) {
    return new Set(text.toLowerCase().replace(/\[\[[rz]\d+\]\]/g, "").match(/[a-z][a-z0-9-]{2,}|[\u3400-\u9fff]{2}/g) || []);
  }
  el("match").onclick = () => {
    const line = editor.value.split("\n")[editor.value.slice(0, editor.selectionStart).split("\n").length-1];
    const query = terms(editor.value.slice(editor.selectionStart, editor.selectionEnd) || line);
    for (const card of cards) {
      const r = choices[card.dataset.rid];
      const termsHere = terms([r.title, r.endpoint, r.cohort, r.model, r.exposure, r.quote].join(" "));
      const matches = [...query].filter(word => termsHere.has(word));
      card.dataset.score = r.available ? matches.length : -1;
      card.querySelector(".ms-score").textContent = matches.slice(0, 4).join(" · ");
    }
    [...cards].sort((a,b) => b.dataset.score-a.dataset.score).forEach(card => el("candidates").append(card));
    if (!cards.some(card => card.dataset.score > 0)) status(t("未匹配到关键词。"));
    else status("");
  };
  function save(revision = false) {
    if (!title.value.trim()) { title.focus(); return status(t("请填写文稿名称。")); }
    const stamps = {}, reviews = {};
    for (const row of claims()) {
      stamps[row.id] = available(row.id)?.stamp || "";
      const vote = verdict(row);
      if (vote) reviews[row.name] = vote;
    }
    return run(async () => {
      const res = await pmApi(endpoint+"save", {...scope, title: title.value, sections: state.sections, reviews, stamps, revision});
      if (res.ok) openDraft(res.draft);
      else status(res.message);
    });
  }
  el("save").onclick = () => save();
  el("drafts").onchange = e => {
    if (!e.target.value) return;
    const target = new URL(location.href);
    target.searchParams.set("draft", e.target.value);
    target.hash = "";
    location.assign(target.href);
  };
  el("editor").querySelectorAll("[data-restore]").forEach(b => b.onclick = async () => {
    if (!isSaved() || !await pmConfirm(t("将所选历史版本另存为最新版本？"))) return;
    run(async () => {
      const res = await pmApi(endpoint+"restore", {...scope, restore: Number(b.dataset.restore)});
      if (res.ok) openDraft(res.draft);
      else status(res.message);
    });
  });
  el("revise").onclick = async () => {
    if (!isSaved()) return;
    if (!editor.value.trim() || editor.value.length > 8000) return status(t("请选择有内容且不超过 8000 字符的章节。"));
    if (!await pmConfirm(t("将当前章节和修改要求发送给已配置的模型？"))) return;
    run(async () => {
      const res = await pmApi(endpoint+"revise", {...scope, section, instruction: el("instruction").value, confirm: true});
      if (!res.ok) return status(res.message);
      el("diff").replaceChildren();
      for (const [op, a, b] of res.changes) {
        if (op === "equal") el("diff").append(document.createTextNode(a));
        else {
          if (a) el("diff").append(node("del", a));
          if (b) el("diff").append(node("ins", b));
        }
      }
      el("model").textContent = res.model;
      suggestion = res.text;
      proposal.hidden = false;
      status("");
    });
  };
  el("reject").onclick = () => { proposal.hidden = true; suggestion = null; };
  el("accept").onclick = () => {
    if (!suggestion) return;
    editor.value = suggestion;
    editor.oninput();
    save(true);
  };
  el("import").onclick = () => {
    if (dirty) return status(t("请先保存版本。"));
    const file = el("file").files[0];
    if (!file || file.size > 8 * 1024 * 1024) return status(t("请选择不超过 8 MB 的 DOCX 文稿。"));
    run(async () => {
      const body = new FormData();
      body.append("file", file);
      body.append("csrf", document.body.dataset.csrf);
      const res = await (await fetch(endpoint+"import", {method: "POST", body})).json();
      if (!res.ok) return status(res.message || t("操作失败"));
      section = "";
      openDraft(res.draft);
    });
  };
  if (el("download")) el("download").onclick = e => {
    if (!isSaved() || claims().some(r => !available(r.id)?.available)) {
      e.preventDefault();
      status(dirty ? t("请先保存版本。") : t("引用依据已变更或缺失，请重新核对后再操作。"));
    }
  };
  if (state.imported) {
    section = tabs.map(tab => tab.dataset.section).find(key => state.sections[key].trim()) || "front";
  }
  const hash = location.hash.slice(1);
  show(tabs.some(tab => tab.dataset.section === hash) ? hash : section);
  selection();
  renderClaims();
})();
