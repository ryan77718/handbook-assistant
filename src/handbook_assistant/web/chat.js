// The Ask screen: send a question to the local server, show the answer with its sources,
// and the passages the model read beside it.
(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const answerEl = $("#answer");
  const passagesEl = $("#passages");
  const timingEl = $("#timing");
  const historyEl = $("#history");
  const historyList = $("#history-list");
  const form = $("#composer");
  const input = $("#question");
  const askBtn = $("#ask-btn");

  const HISTORY_KEY = "handbook-assistant-history";
  const HISTORY_MAX = 6;
  let status = null;          // /api/status
  let history = loadHistory(); // [{id, at, result, passages}]
  let currentId = null;
  let busy = false;

  const COVERS = [
    ["Expenses and travel", "What you can expense, receipts, flights, hotels"],
    ["Time off and leave", "Paid time off, sick leave, parental leave"],
    ["Benefits by country", "Health cover, pensions, allowances in each entity"],
    ["Pay and incentives", "Compensation, bonuses, stock options"],
    ["Joining and leaving", "Onboarding, probation, offboarding"],
    ["Moving and growing", "Promotions, transfers, relocation, visas, learning budgets"],
  ];
  const STARTERS = [
    "How do I expense a flight?",
    "Can I expense a desk for my home office?",
    "Do I need a receipt for every expense?",
    "How does parental leave work in the Netherlands?",
  ];

  // ------------------------------------------------------------------ helpers
  function esc(text) {
    return String(text ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  function shortUrl(url) {
    return url.replace(/^https?:\/\//, "");
  }
  function lastPart(section) {
    if (!section) return "";
    const parts = section.split(" > ");
    return parts[parts.length - 1];
  }
  function sourceName(pageTitle, section) {
    const last = lastPart(section);
    return last ? `${pageTitle} › ${last}` : pageTitle;
  }
  function fmtSeconds(s) {
    return `${Math.round(s)} s`;
  }
  function fmtClock(iso) {
    const d = new Date(iso);
    return d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  }
  function fmtDate(iso) {
    if (!iso) return "–";
    const d = new Date(iso);
    return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
  }
  function loadHistory() {
    try {
      const raw = localStorage.getItem(HISTORY_KEY);
      const list = raw ? JSON.parse(raw) : [];
      return Array.isArray(list) ? list.slice(0, HISTORY_MAX) : [];
    } catch { return []; }
  }
  function saveHistory() {
    try { localStorage.setItem(HISTORY_KEY, JSON.stringify(history)); } catch { /* storage off: keep it in memory */ }
  }
  async function getJSON(url, options) {
    const resp = await fetch(url, options);
    let data = null;
    try { data = await resp.json(); } catch { /* not JSON */ }
    if (!resp.ok) throw new Error((data && data.error) || `The server answered ${resp.status}.`);
    return data;
  }

  // ------------------------------------------------------------------ status and the first view
  async function loadStatus() {
    try {
      status = await getJSON("/api/status");
    } catch {
      status = null;
    }
    const state = $("#model-state");
    if (status) {
      state.dataset.ready = String(status.model_ready);
      $("#model-label").textContent = status.model_ready ? `${status.model} ready` : `${status.model} not running`;
      $("#handbook-stamp").textContent = `GitLab handbook, ${fmtDate(status.handbook_date)}`;
    } else {
      state.dataset.ready = "false";
      $("#model-label").textContent = "Server not reachable";
    }
    if (!currentId) renderAbout();
  }

  function renderAbout() {
    passagesEl.innerHTML = `
      <header><h2 id="passages-heading">This copy of the handbook</h2></header>
      <dl class="kv">
        <div><dt>Pages</dt><dd>${status ? status.pages.toLocaleString() : "–"}</dd></div>
        <div><dt>Handbook sections</dt><dd>${status ? status.sections : "–"}</dd></div>
        <div><dt>Passages searched</dt><dd>${status ? status.passages.toLocaleString() : "–"}</dd></div>
        <div><dt>Passages per answer</dt><dd>${status ? `${status.top_k}, by ${esc(status.search)}` : "–"}</dd></div>
        <div><dt>Handbook version</dt><dd>${status ? `${fmtDate(status.handbook_date)} · ${esc(status.handbook_commit.slice(0, 7))}` : "–"}</dd></div>
        <div><dt>Source</dt><dd><a class="source-link" href="https://handbook.gitlab.com/handbook/">handbook.gitlab.com</a></dd></div>
        <div><dt>Licence</dt><dd>CC BY-SA 4.0, © GitLab</dd></div>
        <div><dt>Model</dt><dd>${status ? esc(status.model) : "–"}, on this PC</dd></div>
      </dl>`;
    timingEl.hidden = true;
  }

  function renderWelcome() {
    currentId = null;
    answerEl.innerHTML = `
      <h2 id="answer-heading">What it covers</h2>
      <ul class="covers">
        ${COVERS.map(([name, detail]) => `<li>${esc(name)}<span>${esc(detail)}</span></li>`).join("")}
      </ul>
      <h3>Questions people ask</h3>
      <div class="starters">
        ${STARTERS.map((q) => `<button class="btn" type="button" data-q="${esc(q)}">${esc(q)}</button>`).join("")}
      </div>`;
    answerEl.querySelectorAll("[data-q]").forEach((btn) =>
      btn.addEventListener("click", () => { input.value = btn.dataset.q; ask(btn.dataset.q); }));
    renderAbout();
    renderHistory();
  }

  // ------------------------------------------------------------------ asking
  function renderPassages(passages, citedIds) {
    const cited = new Set(citedIds || []);
    passagesEl.innerHTML = `
      <header><h2 id="passages-heading">Passages it read</h2><span class="meta">${passages.length} of ${status ? status.passages.toLocaleString() : "–"}</span></header>
      <ol class="passage-list">
        ${passages.map((p) => `
          <li>
            <details>
              <summary>
                <span class="rank">${p.rank}.</span>
                <span class="title">${esc(p.page_title)}</span>
                ${cited.has(p.id) ? '<span class="cited">Cited</span>' : "<span></span>"}
                <span class="section">${esc(p.section || "Page introduction")}</span>
              </summary>
              <div class="text">${esc(p.text)}\n\n<a href="${esc(p.url)}" target="_blank" rel="noopener">Open this section</a></div>
            </details>
          </li>`).join("")}
      </ol>`;
  }

  function renderTiming(result) {
    timingEl.hidden = false;
    $("#timing-kv").innerHTML = `
      <div><dt>Finding passages</dt><dd>${result.search_ms.toLocaleString()} ms</dd></div>
      <div><dt>Writing the answer</dt><dd>${fmtSeconds(result.model_seconds)}</dd></div>
      <div><dt>Model</dt><dd>${esc(result.model)}</dd></div>
      <div><dt>Handbook version</dt><dd>${esc((result.handbook_commit || "").slice(0, 7)) || "–"}</dd></div>`;
  }

  function renderWaiting(question) {
    answerEl.innerHTML = `
      <h2 id="answer-heading" class="asked">${esc(question)}</h2>
      <p class="status"><span class="pill">Reading the handbook</span><span id="elapsed">0 s</span></p>
      <div class="wait" aria-hidden="true"><span class="skeleton"></span><span class="skeleton"></span><span class="skeleton"></span></div>`;
    const started = Date.now();
    const tick = setInterval(() => {
      const el = document.getElementById("elapsed");
      if (!el) { clearInterval(tick); return; }
      el.textContent = `${Math.round((Date.now() - started) / 1000)} s`;
    }, 1000);
    return () => clearInterval(tick);
  }

  function renderResult(entry) {
    const { result, passages } = entry;
    const byId = Object.fromEntries(passages.map((p) => [p.id, p]));
    currentId = entry.id;

    if (result.status === "error") {
      answerEl.innerHTML = `
        <h2 id="answer-heading" class="asked">${esc(result.question)}</h2>
        <div class="error-box">
          <p><span class="pill neg">No answer</span><span>${esc(result.error || "Something went wrong.")}</span></p>
          <button class="text-btn" type="button" id="retry">Try again</button>
        </div>`;
      $("#retry").addEventListener("click", () => ask(result.question));
      renderPassages(passages, []);
      timingEl.hidden = true;
      renderHistory();
      return;
    }

    const citedIds = result.citations.map((c) => c.passage_id);
    if (result.status === "answered") {
      answerEl.innerHTML = `
        <h2 id="answer-heading" class="asked">${esc(result.question)}</h2>
        <p class="status"><span class="pill pos">Answered from the handbook</span><span>${fmtSeconds(result.model_seconds)}</span></p>
        <p class="reply">${esc(result.answer)}</p>
        <h3>${result.citations.length === 1 ? "Source" : "Sources"}</h3>
        <ol class="sources">
          ${result.citations.map((c) => `
            <li>
              <a class="source-link" href="${esc(c.url)}" target="_blank" rel="noopener">${esc(sourceName(c.page_title, c.section))}</a>
              <span class="source-url">${esc(shortUrl(c.url))}</span>
              ${byId[c.passage_id] ? `<details class="source-quote"><summary>Show the handbook text</summary><blockquote>${esc(byId[c.passage_id].text)}</blockquote></details>` : ""}
            </li>`).join("")}
        </ol>`;
    } else {
      answerEl.innerHTML = `
        <h2 id="answer-heading" class="asked">${esc(result.question)}</h2>
        <p class="status"><span class="pill warn">Not covered</span><span>${fmtSeconds(result.model_seconds)}</span></p>
        <p class="reply none">Not in the handbook.</p>
        <h3>Closest sections it checked</h3>
        <ol class="sources">
          ${passages.slice(0, 3).map((p) => `
            <li>
              <a class="source-link plain" href="${esc(p.url)}" target="_blank" rel="noopener">${esc(sourceName(p.page_title, p.section))}</a>
              <span class="source-url">${esc(shortUrl(p.url))}</span>
            </li>`).join("")}
        </ol>`;
    }
    renderPassages(passages, citedIds);
    renderTiming(result);
    renderHistory();
  }

  async function ask(question) {
    question = question.trim();
    if (!question || busy) return;
    busy = true;
    askBtn.disabled = true;
    askBtn.textContent = "Asking";
    const stopTimer = renderWaiting(question);
    let passages = [];
    try {
      passages = await getJSON(`/api/search?q=${encodeURIComponent(question)}`);
      renderPassages(passages, []);
      timingEl.hidden = true;
      const result = await getJSON("/api/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question }),
      });
      if (Array.isArray(result.passages)) passages = result.passages;   // the passages the model actually read
      delete result.passages;
      const entry = { id: `${Date.now()}`, at: new Date().toISOString(), result, passages };
      if (result.status !== "error") {
        history = [entry, ...history].slice(0, HISTORY_MAX);
        saveHistory();
      }
      renderResult(entry);
    } catch (err) {
      renderResult({
        id: `${Date.now()}`, at: new Date().toISOString(), passages,
        result: { question, status: "error", error: `Couldn't reach the Handbook Assistant server. ${err.message}`, citations: [] },
      });
    } finally {
      stopTimer();
      busy = false;
      askBtn.disabled = false;
      askBtn.textContent = "Ask";
    }
  }

  // ------------------------------------------------------------------ earlier questions
  function renderHistory() {
    historyEl.hidden = history.length === 0;
    historyList.innerHTML = history.map((h) => `
      <li>
        <button type="button" data-id="${esc(h.id)}" ${h.id === currentId ? 'aria-current="true"' : ""}>
          <span class="q">${esc(h.result.question)}</span>
          ${h.result.status === "answered" ? '<span class="pill pos">Answered</span>' : '<span class="pill warn">Not covered</span>'}
          <span class="t">${esc(fmtClock(h.at))}</span>
        </button>
      </li>`).join("");
    historyList.querySelectorAll("button[data-id]").forEach((btn) =>
      btn.addEventListener("click", () => {
        const entry = history.find((h) => h.id === btn.dataset.id);
        if (entry) { input.value = entry.result.question; renderResult(entry); }
      }));
  }

  $("#clear-history").addEventListener("click", () => {
    history = [];
    saveHistory();
    renderWelcome();
    input.value = "";
    input.focus();
  });

  form.addEventListener("submit", (e) => { e.preventDefault(); ask(input.value); });
  window.addEventListener("scroll", () => {
    document.querySelector(".topbar").classList.toggle("scrolled", window.scrollY > 4);
  }, { passive: true });

  renderWelcome();
  loadStatus();
})();
