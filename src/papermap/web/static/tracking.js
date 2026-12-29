// New-literature page: run a check, act on candidates, manage watches, follow authors.
(function () {
  const root = document.getElementById("tracking"); if (!root) return;
  const focused = root.dataset.focus === "1";
  const csrf = document.body.dataset.csrf;
  const say = m => (window.pmToast ? window.pmToast(m) : alert(m));
  for (const id of ["tr-weekly","tr-scoring"]) {
    const pane = document.getElementById(id);
    if (!pane) continue;
    if (location.hash === "#" + id) pane.open = true;
    root.querySelector('a[href="#' + id + '"]')?.addEventListener("click", () => { pane.open = true; });
  }
  async function post(url, body) {
    try {
      const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ csrf, ...body }) });
      const data = await r.json().catch(() => null);
      if (data?.ok) window.dispatchEvent(new Event("pm-activity"));
      return r.ok && data ? data : {ok: false, message: data?.message || "HTTP " + r.status};
    } catch { return {ok: false, message: t("网络错误")}; }
  }

  const pm = document.getElementById("tr-pubmed");
  if (pm) {
    const form = pm.querySelector("form");
    const { query, label, term, op, field, recent } = form.elements;
    const add = pm.querySelector("[data-pm-add]"), example = pm.querySelector("[data-pm-example]");
    const preview = pm.querySelector("[data-pm-preview]"), result = pm.querySelector("[data-pm-result]");
    const compare = pm.querySelector("[data-pm-compare]"), report = pm.querySelector("[data-pm-comparison]");
    const restore = pm.querySelector("[data-pm-restore]"), prior = form.elements.namedItem("history");
    const { include, exclude } = form.elements;
    const save = pm.querySelector("button[type=submit]"), error = pm.querySelector("[role=alert]");
    let watchId, previous, revision = 0;
    const fail = message => { error.textContent = message; error.hidden = false; };
    function invalidate() {
      revision++;
      error.hidden = result.hidden = report.hidden = true;
      preview.disabled = compare.disabled = false;
      example.disabled = !!query.value.trim();
      op.disabled = !example.disabled;
    }
    for (const button of root.querySelectorAll("[data-pm-open]")) {
      button.addEventListener("click", () => {
        form.reset();
        watchId = button.closest("[data-watch]")?.dataset.watch;
        label.value = button.dataset.label || "";
        label.readOnly = !!watchId;
        query.value = button.dataset.query || "";
        previous = button.dataset.previous || "";
        restore.hidden = !previous;
        prior.parentElement.hidden = !watchId;
        pm.querySelector(".pm-check").open = false;
        invalidate();
        pm.showModal();
        (watchId ? query : term).focus();
      });
    }
    pm.querySelector("[data-pm-close]").onclick = () => pm.close();
    query.oninput = recent.onchange = invalidate;
    include.oninput = exclude.oninput = prior.onchange = invalidate;
    restore.onclick = () => { query.value = previous; invalidate(); query.focus(); };
    example.onclick = () => { query.value = query.placeholder; invalidate(); };
    term.onkeydown = e => {
      if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); add.click(); }
    };
    add.onclick = () => {
      let value = term.value.trim();
      if (!value) { term.focus(); return; }
      if (/\s/.test(value) && !value.includes('"')) value = '"' + value + '"';
      const previous = query.value.trim();
      const next = (previous ? "(" + previous + ") " + op.value + " " : "") + value + "[" + field.value + "]";
      if (next.length > query.maxLength) return fail(t("请输入检索式，最多 2000 个字符。"));
      query.value = next;
      term.value = "";
      invalidate();
      term.focus();
    };
    preview.onclick = async () => {
      if (term.value.trim()) { term.focus(); return fail(t("请先加入检索词或清空检索词输入框。")); }
      if (!query.reportValidity()) return;
      const request = revision;
      error.hidden = result.hidden = true;
      preview.disabled = true;
      const data = await post("/api/tracking/pubmed/preview", {query: query.value, recent: recent.checked});
      if (revision !== request) return;
      preview.disabled = false;
      if (!data.ok) return fail(data.message || t("网络错误"));
      pm.querySelector("[data-pm-count]").textContent = data.count.toLocaleString();
      pm.querySelector("[data-pm-translation]").textContent = data.translation || data.term;
      pm.querySelector("[data-pm-warn]").textContent = data.warnings.join(" · ");
      const links = pm.querySelector("[data-pm-ids]");
      links.replaceChildren();
      for (const id of data.ids) {
        const a = document.createElement("a");
        a.href = "https://pubmed.ncbi.nlm.nih.gov/" + id + "/";
        a.textContent = "PMID " + id;
        a.target = "_blank"; a.rel = "noreferrer";
        links.append(a);
      }
      result.hidden = false;
    };
    compare.onclick = async () => {
      if (term.value.trim()) { term.focus(); return fail(t("请先加入检索词或清空检索词输入框。")); }
      if (!query.reportValidity()) return;
      const request = revision;
      error.hidden = report.hidden = true;
      compare.disabled = true;
      const data = await post("/api/tracking/pubmed/compare", {
        watch: watchId ? Number(watchId) : null, query: query.value, recent: recent.checked,
        include: include.value, exclude: exclude.value, history: prior.checked
      });
      if (revision !== request) return;
      compare.disabled = false;
      if (!data.ok) return fail(data.message || t("网络错误"));
      report.replaceChildren();
      const current = new Set(data.current.matched), old = new Set(data.saved?.matched);
      function summary(label, item, hits) {
        const n = data.include.filter(id => hits.has(id)).length;
        const rate = data.include.length ? " (" + (100 * n / data.include.length).toFixed(1) + "%)" : "";
        const line = document.createElement("p");
        line.textContent = label + " · " + t("命中") + " " + item.count.toLocaleString()
          + " · " + t("纳入命中") + " " + n + "/" + data.include.length + rate
          + " · " + t("排除命中") + " " + data.exclude.filter(id => hits.has(id)).length + "/" + data.exclude.length;
        report.append(line);
      }
      function group(label, ids) {
        const pane = document.createElement("details"), title = document.createElement("summary");
        title.textContent = label + " · " + ids.length;
        pane.append(title);
        for (const id of ids) {
          const link = document.createElement("a");
          link.href = "https://pubmed.ncbi.nlm.nih.gov/" + id + "/";
          link.target = "_blank"; link.rel = "noreferrer";
          link.textContent = "PMID " + id + (data.titles[id] ? " · " + data.titles[id] : "");
          pane.append(link);
        }
        report.append(pane);
      }
      if (data.saved) summary(t("已保存检索式"), data.saved, old);
      summary(t("当前检索式"), data.current, current);
      group(t("未命中的纳入论文"), data.include.filter(id => !current.has(id)));
      group(t("命中的排除论文"), data.exclude.filter(id => current.has(id)));
      if (data.saved) {
        group(t("对照集中新增命中"), data.current.matched.filter(id => !old.has(id)));
        group(t("对照集中不再命中"), data.saved.matched.filter(id => !current.has(id)));
      }
      if (data.unavailable) report.append(t("缺少有效 PMID，未比较") + " · " + data.unavailable);
      report.hidden = false;
    };
    form.onsubmit = async e => {
      e.preventDefault();
      if (save.disabled) return;
      if (term.value.trim()) { term.focus(); return fail(t("请先加入检索词或清空检索词输入框。")); }
      save.disabled = true;
      const url = "/api/tracking/watches";
      const data = watchId ? await post(url + "/" + watchId, {query: query.value})
        : await post(url, {kind: "pubmed", label: label.value, query: query.value});
      save.disabled = false;
      if (!data.ok) return fail(data.message || t("保存失败"));
      history.replaceState(history.state, "", "#tr-watches");
      location.reload();
    };
  }

  const watches = document.getElementById("tr-watches");
  if (watches) {
    const reveal = () => {
      const pane = watches.closest("details");
      if (pane) pane.open = true;
    };
    if (location.hash === "#tr-watches") {
      reveal();
      watches.scrollIntoView({block: "start"});
    }
    root.querySelector('a[href="#tr-watches"]')?.addEventListener("click", reveal);
  }
  const watchForm = document.getElementById("tr-new-watch");
  watchForm?.addEventListener("submit", async e => {
    e.preventDefault();
    const save = watchForm.querySelector("button");
    if (save.disabled) return;
    save.disabled = true;
    const error = watchForm.querySelector("[role=alert]");
    error.hidden = true;
    const result = await post("/api/tracking/watches", Object.fromEntries(new FormData(watchForm)));
    if (!result.ok) {
      error.textContent = result.message || t("保存失败");
      error.hidden = false;
      save.disabled = false;
      return;
    }
    history.replaceState(history.state, "", "#tr-watches");
    location.reload();
  });

  const run = document.getElementById("tr-run");
  const live = document.getElementById("tr-live");
  const panel = document.getElementById("tr-network");
  const diagnose = document.getElementById("tr-diagnose");
  const retryButtons = root.querySelectorAll?.("[data-retry-source]") || [];
  const firstButtons = root.querySelectorAll?.("[data-first-watch]") || [];
  const enableChecks = yes => {
    run.disabled = !yes;
    for (const btn of retryButtons) btn.disabled = !yes;
    for (const btn of firstButtons) btn.disabled = !yes;
    if (diagnose) diagnose.disabled = !yes;
  };
  const controlForm = document.getElementById("tr-control-form");
  if (controlForm) {
    if (location.hash === "#tr-control") document.getElementById("tr-control").open = true;
    controlForm.addEventListener("submit", async event => {
      event.preventDefault();
      const save = controlForm.querySelector("button"), error = controlForm.querySelector("[role=alert]");
      if (save.disabled) return;
      const daily_limits = {};
      for (const kind of ["rank", "review", "read"]) {
        const input = controlForm.elements.namedItem(kind);
        daily_limits[kind] = input.value === "" ? null : input.valueAsNumber;
      }
      error.hidden = true;
      save.disabled = true;
      const result = await post("/api/tracking/control", {daily_limits, daily_time: controlForm.elements.daily_time.value});
      if (!result.ok) {
        error.textContent = result.message || t("保存失败");
        error.hidden = false;
        save.disabled = false;
        return;
      }
      history.replaceState(history.state, "", "#tr-control");
      location.reload();
    });
  }
  if (panel) {
    const opener = document.getElementById("tr-network-open");
    const auto = document.getElementById("tr-auto");
    const hint = document.getElementById("tr-net-hint");
    const expand = value => {
      panel.hidden = !value;
      opener.setAttribute("aria-expanded", String(value));
      const url = new URL(location.href);
      if (value) url.hash = "tr-network";
      else if (url.hash === "#tr-network") url.hash = "";
      history.replaceState(history.state, "", url);
    };
    opener.addEventListener("click", () => expand(panel.hidden));
    document.getElementById("tr-network-jump").addEventListener("click", () => {
      expand(true); opener.scrollIntoView({block:"start"}); opener.focus({preventScroll:true});
    });
    if (location.hash === "#tr-network") expand(true);
    auto.addEventListener("change", async () => {
      const enabled = auto.checked;
      auto.disabled = true;
      const result = await post("/api/tracking/recovery", {enabled});
      auto.disabled = false;
      auto.checked = result.ok ? result.automatic : !enabled;
      say(result.ok ? (auto.checked ? t("已开启自动补查") : t("已关闭自动补查")) : result.message || t("操作失败"));
    });
    diagnose.addEventListener("click", async () => {
      if (diagnose.disabled || run.disabled) return;
      enableChecks(false);
      hint.hidden = true;
      const before = diagnose.textContent;
      diagnose.textContent = t("正在检测…");
      const results = {};
      try {
        await Promise.all([...panel.querySelectorAll("[data-check-source]")].map(async row => {
          const source = row.dataset.checkSource;
          const status = row.querySelector(".tr-net-status"), timing = row.querySelector(".tr-net-time");
          row.dataset.connection = "busy";
          status.textContent = t("正在检测…");
          timing.textContent = "";
          const check = await post("/api/tracking/connection", {source});
          results[source] = check;
          row.dataset.connection = check.ok ? "ready" : "failed";
          status.textContent = check.ok ? t("连接正常") : check.reason === "busy" ? t("请稍后再测")
            : check.label || check.message || t("来源暂时不可用");
          if (Number.isFinite(check.elapsed_ms) && check.reason !== "busy")
            timing.textContent = check.elapsed_ms ? check.elapsed_ms.toLocaleString() + " ms" : "< 1 ms";
        }));
        const pm = results.pubmed;
        if (pm?.reason === "cert") {
          hint.textContent = t("证书未通过校验。请检查系统日期和网络证书，Taionis Papers 已停止本次连接。");
        } else if (pm?.reason === "tls" && results.europepmc?.ok) {
          hint.textContent = t("PubMed 安全连接中断，Europe PMC 可用。可先补查，恢复后再重试原站。");
        } else if (pm?.ok) {
          hint.textContent = t("PubMed 已返回可核对的记录。检测不会改变订阅进度，可在来源列表重试未完成的订阅。");
        } else {
          hint.textContent = t("请检查当前网络或代理，稍后再试。检测不会修改订阅进度。");
        }
        hint.hidden = false;
      } finally {
        enableChecks(true);
        diagnose.textContent = before;
      }
    });
  }
  document.getElementById("tr-origin")?.addEventListener("change", e => {
    const url = new URL(location.href);
    url.searchParams.delete("offset");
    url.searchParams.delete("candidate");
    url.hash = "";
    if (focused) url.searchParams.set("focus", "1");
    if (e.target.value) {
      url.searchParams.set("origin", e.target.value);
      url.searchParams.set("all", "1");
    } else {
      url.searchParams.delete("origin");
      url.searchParams.delete("all");
    }
    location.href = url.href;
  });

  async function waitDone() {
    for (;;) {
      await new Promise(r => setTimeout(r, 1800));
      const s = await fetch("/api/tracking/status", {cache:"no-store"}).then(r => r.json()).catch(() => null);
      if (s?.running === false) { location.reload(); return; }
      if (!live || !s?.progress) continue;
      const p = s.progress;
      const name = p.source === "europepmc" ? t("Europe PMC 补查") : t("检查订阅");
      live.textContent = name + " · " + p.done + " / " + p.total + " · " + t("新增") + " " + p.new;
      live.hidden = false;
    }
  }
  async function checkSources(source, watchId) {
    if (run.disabled) return;
    const label = run.textContent;
    enableChecks(false);
    run.textContent = t("检查中…");
    const body = watchId ? {watch_id: watchId} : source ? {retry_source:source} : {force:true};
    const j = await post("/api/tracking/run", body);
    if (j.ok) { waitDone(); return; }
    say(j.message || t("操作失败"));
    enableChecks(true);
    run.textContent = label;
  }
  run.addEventListener("click", () => checkSources(""));
  for (const btn of retryButtons) btn.addEventListener("click", () => checkSources(btn.dataset.retrySource));
  for (const btn of firstButtons) btn.addEventListener("click", () => {
    if (btn.closest("#tr-control")) history.replaceState(history.state, "", "#tr-control");
    checkSources("", Number(btn.dataset.firstWatch));
  });
  if (run.disabled) waitDone();

  const here = root.dataset.status;
  const tabCount = k => document.querySelector(`.tr-tab[data-tr-status="${k}"] i`);
  function bump(k, d) { const el = k && tabCount(k); if (el) el.textContent = Math.max(0, (parseInt(el.textContent, 10) || 0) + d); }
  // Only confirmed changes shift the following page and the tab counts.
  function moveOut(card, to, readOnly = false) {
    if (to === here) return;
    const priority = document.getElementById("tr-priority");
    if (priority) {
      priority.querySelector(`[data-priority="${card.dataset.cand}"]`)?.remove();
      if (!priority.querySelector("[data-priority]")) priority.querySelector("[data-priority-done]").hidden = false;
    }
    if (!readOnly) { bump(here, -1); bump(to, +1); }
    const list = card.parentElement;
    // Moving a displayed candidate out shifts the following results one row earlier.
    const next = list.querySelector("[data-next-candidates]");
    if (next) {
      const url = new URL(next.href);
      url.searchParams.set("offset", Math.max(0, Number(url.searchParams.get("offset")) - 1));
      next.href = url.href;
    }
    card.style.height = card.offsetHeight + "px";
    card.classList.add("tr-leaving");
    requestAnimationFrame(() => { card.style.height = "0px"; });
    setTimeout(() => {
      card.remove();
      if (list && !list.querySelector(".tr-card")) {
        const p = document.createElement("p");
        p.className = "ev-empty";
        p.textContent = focused ? t("这组看完了。") : here === "new" ? t("暂时没有新的候选。点「立即检查」或等每天的自动检查。") : t("这里还是空的。");
        list.appendChild(p);
      }
    }, 320);
  }

  async function followTake(cid, dest) {
    for (let i = 0; i < 120; i++) {
      await new Promise(r => setTimeout(r, i < 10 ? 1000 : 2500));
      let st;
      try { st = await (await fetch(`/api/tracking/candidates/${cid}/take`)).json(); } catch (e) { continue; }
      if (st?.running) continue;
      if (!st?.ok) { say(st?.message || t("操作失败")); return false; }
      const where = (st.dest || dest) === "library" ? t("文献库") : t("试读区");
      if (st.downloaded) say(`${t("已下载公开免费的 PDF，正在放进")}${where}${t("、生成卡片…")}`);
      else if (st.awaiting) say(`${t("没有公开免费的 PDF，已放进")}${where}${t("，标为「缺 PDF」；点开这篇可以手动添加")}`);
      else if (st.already) say(t("这篇已经在文献库里了"));
      if (window.pmStartPolling) window.pmStartPolling();
      return true;
    }
    return false;
  }

  root.addEventListener("click", async e => {
    const b = e.target.closest("[data-tact], [data-tr-mark]");
    if (b) {
      if (b.disabled) return;
      const card = b.closest("[data-cand]"), cid = card.dataset.cand;
      const actions = card.querySelectorAll("[data-tact], [data-tr-mark]");
      const action = b.dataset.tact, dest = b.dataset.dest || "";
      // One decision per card, including clicks on a different action while the POST is pending.
      actions.forEach(el => { el.disabled = true; });
      try {
        if (b.dataset.trMark) {
          const seen = b.dataset.on === "1";
          const j = await post("/api/tracking/brief", {project:0, token:b.dataset.trMark, seen});
          if (!j.ok) { say(j.message || t("操作失败")); return; }
          if (seen && root.dataset.read !== "1") {
            moveOut(card, "", true);
          } else {
            b.dataset.on = seen ? "0" : "1";
            b.textContent = seen ? t("标为未读") : t("我看过了");
          }
          return;
        }
        const j = await post(`/api/tracking/candidates/${cid}`, { action, dest });
        if (!j.ok) { say(j.message || t("操作失败")); return; }
        if (action !== "take") { moveOut(card, action); return; }
        if (j.already) { moveOut(card, "imported"); say(t("这篇已经在文献库里了")); return; }
        if (j.checking) say(t("正在找公开免费的 PDF…"));
        else moveOut(card, "wanted");
        if (await followTake(cid, dest)) {
          if (j.checking || here === "wanted") moveOut(card, "imported");
          else { bump("wanted", -1); bump("imported", 1); }
        }
      } finally {
        if (!card.classList.contains("tr-leaving")) actions.forEach(el => { el.disabled = false; });
      }
      return;
    }
    const w = e.target.closest("[data-wact]");
    if (w && w.dataset.wact !== "toggle") {
      const box = w.closest("[data-watch]"), id = box.dataset.watch;
      const body = w.dataset.wact === "save" ? { query: box.querySelector("[data-wquery]").value }
        : { delete: true };
      if (body.delete) {
        const prompt = w.dataset.wact === "delete-query"
          ? t("删除此订阅？已发现的文献会保留。") : t("取消关注这位作者？");
        if (!await window.pmConfirm(prompt)) return;
      }
      const j = await post(`/api/tracking/watches/${id}`, body);
      if (!j.ok) { say(j.message || t("操作失败")); return; }
      say(t("已保存，下次检查生效")); location.reload();
    }
  });
  root.addEventListener("change", async e => {
    const w = e.target.closest("[data-wact=toggle]"); if (!w) return;
    const box = w.closest("[data-watch]");
    const j = await post(`/api/tracking/watches/${box.dataset.watch}`, { enabled: w.checked });
    if (!j.ok) { say(j.message || t("操作失败")); w.checked = !w.checked; return; }
    box.classList.toggle("off", !w.checked);
    if (controlForm) location.reload();
  });

  // Server-rendered buttons can be visible before this script loads.
  // Unlock only the controls that are waiting for handlers. A running
  // check or a score button waiting for its cost estimate stays disabled.
  for (const control of root.querySelectorAll("[data-tr-init]")) {
    control.removeAttribute("data-tr-init");
    control.disabled = false;
  }

  // follow an author
  const q = document.getElementById("tr-author-q"), res = document.getElementById("tr-author-res");
  let timer = null;
  q.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const v = q.value.trim(); res.replaceChildren();
      if (v.length < 3) return;
      const j = await fetch("/api/tracking/authors?q=" + encodeURIComponent(v)).then(r => r.json()).catch(() => ({}));
      if (!j.ok) { say(j.message || t("查询失败")); return; }
      for (const a of j.authors) {
        const row = document.createElement("button");
        row.type = "button"; row.className = "tr-author-hit";
        const name = document.createElement("b"); name.textContent = a.name;
        const meta = document.createElement("span"); meta.className = "muted small";
        meta.textContent = ` ${a.institution || ""} · ${a.works} ${t("篇")}`;
        row.append(name, meta);
        row.addEventListener("click", async () => {
          const r = await post("/api/tracking/authors", { id: a.id, name: a.name });
          if (!r.ok) { say(r.message || t("操作失败")); return; }
          say(t("已关注，下次检查时查找这位作者的新论文")); location.reload();
        });
        res.append(row);
      }
      if (!j.authors.length) res.textContent = t("没有找到");
    }, 450);
  });
})();

// AI screening lenses: sort / filter by a lens, score the candidates, manage lenses and the switch
(function () {
  const root = document.getElementById("tracking"); if (!root) return;
  const csrf = document.body.dataset.csrf;
  const say = m => (window.pmToast ? window.pmToast(m) : alert(m));
  const post = (url, body) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ csrf, ...body }) }).then(r => r.json()).catch(() => ({ ok: false, message: t("操作失败") }));
  const reload = () => (window.pmHardReload ? window.pmHardReload() : location.reload());
  const KEY = "pm_tracking_lens";
  const focused = root.dataset.focus === "1";

  const lensSel = document.getElementById("tr-lens"), minSel = document.getElementById("tr-min");
  const go = (lens, min, restore = false) => {
    const u = new URL(location.href);
    u.searchParams.delete("offset"); u.searchParams.delete("candidate"); u.hash = "";
    if (focused) u.searchParams.set("focus", "1");
    else if (!u.searchParams.has("status") && !restore) u.searchParams.set("status", root.dataset.status);
    u.searchParams.set("lens", lens || "0");
    min && +min > 0 && (lens || focused) ? u.searchParams.set("min", min) : u.searchParams.delete("min");
    try { localStorage.setItem(KEY, lens || ""); } catch (e) { /* private mode */ }
    if (restore) location.replace(u.href);
    else location.href = u.href;
  };
  // the page opens on the lens used last
  const asked = new URLSearchParams(location.search);
  let last = ""; try { last = localStorage.getItem(KEY) || ""; } catch (e) { /* */ }
  const bookmarked = /^#cand-(\d+)$/.exec(location.hash);
  if (bookmarked && !asked.has("candidate") && !document.getElementById(location.hash.slice(1))) {
    location.replace("/tracking?candidate=" + bookmarked[1] + location.hash);
    return;
  }
  if (!bookmarked && !asked.size && last && lensSel && [...lensSel.options].some(o => o.value === last)) { go(last, 0, true); return; }
  lensSel && lensSel.addEventListener("change", () => go(lensSel.value, focused ? minSel.value : 0));
  minSel && minSel.addEventListener("change", () => go(lensSel.value, minSel.value));

  const low = document.getElementById("tr-low");
  low?.addEventListener("submit", async event => {
    event.preventDefault();
    const button = low.querySelector("button"), field = low.elements.threshold, note = low.querySelector("[role=status]");
    const threshold = field.valueAsNumber, url = `/api/tracking/lenses/${low.dataset.lens}/low-scores`;
    button.disabled = field.disabled = true;
    try {
      const match = await post(url, {threshold});
      if (!match.ok) throw Error(match.message);
      note.textContent = t("符合条件的篇数") + " · " + match.count;
      if (!match.count) return;
      const topic = lensSel.selectedOptions[0].textContent;
      const prompt = topic + "\n" + t("AI 评分低于") + " " + threshold + " · " + match.count + " " + t("篇")
        + "\n" + t("移入「不感兴趣」后，各主题的新文献列表都会隐藏这些论文。可以在「不感兴趣」中移回。");
      if (!await window.pmConfirm(prompt)) return;
      const applied = await post(url, {threshold, preview: match.preview});
      if (!applied.ok) throw Error(applied.message);
      reload();
    } catch (error) {note.textContent = error.message || t("操作失败");}
    finally {button.disabled = field.disabled = false;}
  });

  // scoring
  const bar = document.getElementById("tr-lens-status");
  const modelEstimate = bar?.querySelector("[data-estimated-model]");
  async function loadEstimate() {
    const retry = bar.querySelector("[data-retry-estimate]");
    retry.hidden = true;
    modelEstimate.textContent = t("加载中…");
    try {
      const response = await fetch(`/api/tracking/lenses/${bar.dataset.lens}/estimate`);
      if (!response.ok) throw Error();
      const quote = await response.json();
      if (!quote.ok) throw Error();
      modelEstimate.textContent = quote.model;
      for (const button of bar.querySelectorAll("[data-lens-score]")) {
        const price = button.querySelector("[data-price]");
        if (price) {
          const estimate = button.dataset.lensScore === "300"
            ? await fetch(`/api/tracking/lenses/${bar.dataset.lens}/estimate?n=300`).then(r => r.json()) : quote;
          if (!estimate.ok) throw Error();
          const { calls, cost } = estimate;
          price.textContent = quote.subscription ? " · " + calls + " " + t("次调用（订阅额度）")
            : " · " + calls + " " + t("次调用") + " ≈ $" + cost.toFixed(3);
        }
        button.disabled = !quote.pending;
      }
    } catch {
      modelEstimate.textContent = t("操作失败");
      retry.hidden = false;
    }
  }
  if (modelEstimate) {
    bar.querySelector("[data-retry-estimate]").addEventListener("click", loadEstimate);
    const section = document.getElementById("tr-scoring");
    const estimateOnOpen = () => {
      if (!section.open) return;
      section.removeEventListener("toggle", estimateOnOpen);
      loadEstimate();
    };
    if (section.open) loadEstimate();
    else section.addEventListener("toggle", estimateOnOpen);
  }
  async function follow(id) {
    for (;;) {
      await new Promise(r => setTimeout(r, 2000));
      const st = await fetch(`/api/tracking/lenses/${id}/status`).then(r => r.json()).catch(() => ({}));
      const done = bar && bar.querySelector("[data-lens-done]"); if (done && st.done != null) done.textContent = st.done;
      if (!st.running) {
        if (st.error) say(st.error);
        else if (st.limited) say(t("今日复筛已达上限，未处理的候选仍可稍后打分。"));
        reload();
        return;
      }
    }
  }
  if (bar) {
    bar.addEventListener("click", async e => {
      const b = e.target.closest("[data-lens-score]"), s = e.target.closest("[data-lens-stop]");
      if (b) {
        b.disabled = true;
        const j = await post(`/api/tracking/lenses/${bar.dataset.lens}/score`, { n: +b.dataset.lensScore, newest: b.hasAttribute("data-newest") });
        if (!j.ok) { b.disabled = false; say(j.message || t("操作失败")); return; }
        bar.innerHTML = "";
        const span = document.createElement("span");
        span.append(t("正在打分") + " ");
        const done = document.createElement("b"); done.dataset.lensDone = ""; done.textContent = "0";
        span.append(done, ` / ${j.total || ""} `);
        const stop = document.createElement("button"); stop.type = "button"; stop.className = "ghost small";
        stop.dataset.lensStop = ""; stop.textContent = t("停止");
        bar.append(span, stop);
        follow(bar.dataset.lens);
      } else if (s) {
        s.disabled = true;
        await post(`/api/tracking/lenses/${bar.dataset.lens}/stop`, {});
      }
    });
    if (bar.dataset.running === "1") follow(bar.dataset.lens);
  }

  // the dialog: switch, model, lenses
  const dlg = document.getElementById("tr-lens-dialog");
  if (!dlg) return;
  const sf = document.getElementById("tr-screen-form");
  const openButton = document.getElementById("tr-lens-open");
  const retryModels = sf.querySelector("[data-retry-models]");
  let modelRequest;
  function loadModels() {
    if (modelRequest) return;
    retryModels.hidden = true;
    modelRequest = fetch("/api/tracking/screen/models").then(async response => {
      if (!response.ok) throw Error();
      const {models} = await response.json();
      const select = sf.elements.model, selected = select.value;
      const options = [new Option(t("主模型"), "main")];
      for (const model of models) {
        if (model.key !== "main") options.push(new Option(model.label, model.key));
      }
      if (!options.some(option => option.value === selected)) options.push(new Option(selected, selected));
      select.replaceChildren(...options);
      select.value = selected;
    }).catch(() => { modelRequest = null; retryModels.hidden = false; });
  }
  openButton.addEventListener("click", () => { dlg.showModal(); loadModels(); });
  retryModels.addEventListener("click", loadModels);
  const controls = Array.from(sf.querySelectorAll("input,select"));
  const state = document.getElementById("tr-screen-state");
  const readSettings = () => ({enabled: sf.elements.enabled.checked, auto: sf.elements.auto.checked, model: sf.elements.model.value});
  let confirmed = readSettings(), changed = false, saving = false;
  sf.addEventListener("change", async () => {
    if (saving) return;
    saving = true;
    controls.forEach(el => {el.disabled = true;});
    const form = document.getElementById("tr-lens-form");
    form.inert = true;
    try {
      const result = await post("/api/tracking/screen", {...readSettings(), lens: Number(lensSel?.value || 0)});
      if (!result.ok) throw Error(result.message || t("保存失败"));
      confirmed = result.settings;
      changed = true;
      openButton.textContent = t("AI 筛选") + " · " + t(confirmed.enabled ? "已开" : "已关");
      state.textContent = t("已保存");
    } catch (error) {
      sf.elements.enabled.checked = confirmed.enabled;
      sf.elements.auto.checked = confirmed.auto;
      sf.elements.model.value = confirmed.model;
      state.textContent = error.message || t("保存失败");
      say(state.textContent);
    } finally {
      controls.forEach(el => {el.disabled = false;});
      form.inert = false;
      saving = false;
      if (changed && !dlg.open) reload();
    }
  });
  dlg.addEventListener("close", () => {if (changed && !saving) reload();});
  const f = document.getElementById("tr-lens-form"), msg = f.querySelector("[data-lens-msg]");
  const fe = n => f.elements[n];  // f.id / f.name are the form's own attributes
  const showKind = () => {
    const k = (f.querySelector("input[name=kind]:checked") || {}).value;
    f.querySelectorAll("[data-for-kind]").forEach(el => { el.hidden = el.dataset.forKind !== k; });
  };
  f.addEventListener("change", e => { if (e.target.name === "kind") showKind(); });
  showKind();
  const reset = () => {
    f.reset(); fe("id").value = ""; msg.hidden = true;
    f.querySelector("[data-lens-form-title]").textContent = t("新建视角"); showKind();
  };
  f.querySelector("[data-lens-reset]").addEventListener("click", reset);
  f.querySelector("[data-lens-close]").addEventListener("click", () => dlg.close());
  dlg.addEventListener("click", async e => {
    const row = e.target.closest("[data-lens-row]"); if (!row) return;
    if (e.target.closest("[data-lens-edit]")) {
      fe("id").value = row.dataset.lensRow;
      const kind = f.querySelector(`input[name=kind][value="${row.dataset.kind}"]`); if (kind) kind.checked = true;
      if (row.dataset.project) fe("project_id").value = row.dataset.project;
      fe("name").value = row.dataset.name; fe("description").value = row.dataset.description; fe("keywords").value = row.dataset.keywords;
      f.querySelector("[data-lens-form-title]").textContent = t("编辑视角"); showKind(); fe("name").focus();
    } else if (e.target.closest("[data-lens-del]")) {
      if (!await window.pmConfirm(t("删除这个视角和它的打分？候选本身不受影响。"))) return;
      const j = await post(`/api/tracking/lenses/${row.dataset.lensRow}`, { delete: true });
      if (j.ok) reload(); else say(j.message || t("操作失败"));
    }
  });
  f.addEventListener("submit", async e => {
    e.preventDefault();
    const body = { kind: (f.querySelector("input[name=kind]:checked") || {}).value, project_id: fe("project_id") ? fe("project_id").value : "",
                   name: fe("name").value, description: fe("description").value, keywords: fe("keywords").value };
    const j = await post(fe("id").value ? `/api/tracking/lenses/${fe("id").value}` : "/api/tracking/lenses", body);
    if (!j.ok) { msg.hidden = false; msg.textContent = j.message || t("保存失败"); return; }
    try { localStorage.setItem(KEY, String(j.id)); } catch (err) { /* */ }
    const u = new URL(location.href); u.searchParams.set("lens", j.id); u.searchParams.delete("min");
    u.searchParams.delete("offset"); u.searchParams.delete("candidate"); u.hash = "";
    location.href = u.href;
  });
})();
