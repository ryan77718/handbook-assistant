// The Scorecard screen: how often the assistant is right, and where it goes wrong.
(() => {
  "use strict";

  const $ = (sel, el = document) => el.querySelector(sel);
  const card = $("#card");
  const OUTCOME = {
    correct: { label: "Correct", pill: "pos" },
    correct_refusal: { label: "Correctly not covered", pill: "pos" },
    wrongly_refused: { label: "Wrongly refused", pill: "" },
    wrong_answer: { label: "Wrong answer", pill: "neg" },
    made_up: { label: "Made up an answer", pill: "neg" },
    error: { label: "Error", pill: "warn" },
  };
  const TYPES = [
    ["answerable", "Answerable", "the handbook states the answer"],
    ["tricky", "Tricky", "answerable, but easy to get wrong"],
    ["not_covered", "Not covered", "should say Not in the handbook"],
  ];
  let report = null;
  let runs = [];
  let filter = "all";
  let picked = null;

  const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtPct = (v) => (v === null || v === undefined ? "–" : `${Math.round(v)}`);
  const fmtDate = (iso) => (iso ? new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }) : "–");
  const isMiss = (r) => !["correct", "correct_refusal"].includes(r.outcome);
  const isConfidentWrong = (r) => r.outcome === "wrong_answer" || r.outcome === "made_up";
  const pageUrl = (page) => {
    let p = page.replace(/\.md$/, "").replace(/_index$/, "").replace(/\/$/, "");
    return `https://handbook.gitlab.com/handbook/${p}${p ? "/" : ""}`;
  };

  function reasonKey(r) {
    if (r.outcome === "made_up") return "Answered a question the handbook doesn't cover";
    if (r.outcome === "error") return "The model didn't reply";
    const reason = r.reason || "";
    if (reason.startsWith("Search didn't find")) return "Search didn't find the right page";
    if (reason.startsWith("Found the page")) return "Found the page, then said it wasn't covered";
    if (reason.startsWith("Used a fact")) return "Used a fact that doesn't apply";
    if (reason.startsWith("Answer is missing")) return "Found the page, missed a key fact";
    return reason || "Other";
  }

  const REASON_NOTE = {
    "Search didn't find the right page": "None of the passages the model read came from the page with the answer.",
    "Found the page, then said it wasn't covered": "The right page was in front of the model, but it refused.",
    "Found the page, missed a key fact": "It answered from the right page but left out or changed a key fact.",
    "Used a fact that doesn't apply": "It used a figure from a neighbouring case, such as another country.",
    "Answered a question the handbook doesn't cover": "It should have said Not in the handbook.",
    "The model didn't reply": "The local model returned an error.",
  };

  async function getJSON(url) {
    const resp = await fetch(url);
    const data = await resp.json().catch(() => null);
    if (!resp.ok) throw Object.assign(new Error((data && data.error) || `HTTP ${resp.status}`), { status: resp.status });
    return data;
  }

  // ---------------------------------------------------------------- blocks
  function kpis(s) {
    const cw = s.confident_wrong;
    return `
      <section class="kpis" aria-label="Headline results">
        <div class="kpi lead">
          <p class="kpi-label">Correct answers</p>
          <p class="kpi-value num">${fmtPct(s.correct_pct)}<span class="unit">%</span></p>
          <p class="kpi-sub">${s.correct} of ${s.answerable} questions the handbook answers</p>
        </div>
        <div class="kpi">
          <p class="kpi-label">Cited the right page</p>
          <p class="kpi-value num">${fmtPct(s.right_page_pct)}<span class="unit">%</span></p>
          <p class="kpi-sub">${s.right_page} of ${s.answerable}; search found it for ${s.search_found}</p>
        </div>
        <div class="kpi">
          <p class="kpi-label">Said "Not in the handbook" when it should</p>
          <p class="kpi-value num">${fmtPct(s.correct_refusals_pct)}<span class="unit">%</span></p>
          <p class="kpi-sub">${s.correct_refusals} of ${s.not_covered} questions it doesn't cover</p>
        </div>
        <div class="kpi">
          <p class="kpi-label">Confident wrong answers</p>
          <p class="kpi-value num${cw > 0 ? " bad" : ""}">${cw}</p>
          <p class="kpi-sub">${s.wrong_answers} wrong, ${s.made_up} made up; ${s.wrongly_refused} wrongly refused</p>
        </div>
      </section>`;
  }

  function unitsPanel(rows) {
    const kinds = new Set(rows.map((r) => (isConfidentWrong(r) ? "confident_wrong" : r.outcome)));
    const legend = [
      ["right", "Right", kinds.has("correct") || kinds.has("correct_refusal")],
      ["wrongly_refused", "Wrongly refused", kinds.has("wrongly_refused")],
      ["confident_wrong", "Confident wrong", kinds.has("confident_wrong")],
    ].filter((k) => k[2]).map(([o, label]) => `<span><i data-o="${o}"></i>${label}</span>`).join("");
    const groups = TYPES.map(([type, name, desc]) => {
      const rs = rows.filter((r) => r.type === type);
      if (!rs.length) return "";
      const right = rs.filter((r) => !isMiss(r)).length;
      return `
        <div class="unit-row">
          <p class="label"><b>${name}: ${right} of ${rs.length}</b>${desc}</p>
          <div class="cells" role="group" aria-label="${name} questions">
            ${rs.map((r) => `<button class="cell" type="button" data-id="${esc(r.id)}" data-o="${r.outcome}"
              aria-pressed="false" aria-label="${esc(r.id)}: ${esc(OUTCOME[r.outcome].label)}. ${esc(r.question)}" title="${esc(r.id)} · ${esc(r.question)}"></button>`).join("")}
          </div>
        </div>`;
    }).join("");
    return `
      <section class="panel span-12" aria-labelledby="units-h">
        <header><h2 id="units-h">Every question</h2><div class="legend">${legend}</div></header>
        <div class="units-wrap">
          <div class="units">${groups}</div>
          <div class="picked" id="picked" aria-live="polite"></div>
        </div>
      </section>`;
  }

  function pickedHtml(r) {
    const o = OUTCOME[r.outcome];
    const pages = (r.expected_pages || []).map((p) => `<a href="${esc(pageUrl(p))}" target="_blank" rel="noopener">${esc(p)}</a>`).join(", ") || "–";
    const cited = (r.citations || []).map((u) => `<a href="${esc(u)}" target="_blank" rel="noopener">${esc(u.replace(/^https:\/\/handbook\.gitlab\.com\/handbook\//, ""))}</a>`).join(", ") || "–";
    return `
      <p class="q">${esc(r.id)} · ${esc(r.question)}</p>
      <p class="line"><span class="pill ${o.pill}">${o.label}</span><span>${esc(r.topic)}</span>${r.reason ? `<span>${esc(r.reason)}</span>` : ""}</p>
      <dl>
        <dt>It said</dt><dd>${esc(r.answer || r.error || "–")}</dd>
        <dt>Expected</dt><dd>${esc(r.expected_answer || "Not in the handbook.")}</dd>
        ${r.type !== "not_covered" ? `<dt>Right page</dt><dd>${pages}</dd><dt>It cited</dt><dd>${cited}</dd>` : ""}
      </dl>`;
  }

  function pick(id) {
    const r = report.rows.find((x) => x.id === id);
    if (!r) return;
    picked = id;
    document.querySelectorAll(".cell").forEach((c) => c.setAttribute("aria-pressed", String(c.dataset.id === id)));
    $("#picked").innerHTML = pickedHtml(r);
  }

  function reasonsPanel(rows) {
    const misses = rows.filter(isMiss);
    const counts = {};
    misses.forEach((r) => { const k = reasonKey(r); counts[k] = (counts[k] || 0) + 1; });
    const list = Object.entries(counts).sort((a, b) => b[1] - a[1]);
    const max = list.length ? list[0][1] : 1;
    const wrongPage = rows.filter((r) => r.outcome === "correct" && r.cited_right_page === false).length;
    return `
      <section class="panel" aria-labelledby="why-h">
        <header><h2 id="why-h">Why it missed</h2><span class="meta">${misses.length} misses</span></header>
        ${list.length ? `<ol class="reasons">
          ${list.map(([k, n]) => `<li><div class="top"><span>${esc(k)}</span><span class="num">${n}</span></div>${REASON_NOTE[k] ? `<p class="note">${esc(REASON_NOTE[k])}</p>` : ""}<div class="bar" style="width:${(88 * n / max).toFixed(1)}%"></div></li>`).join("")}
        </ol>` : '<p class="empty-line">No misses in this run.</p>'}
        ${wrongPage ? `<p class="meta" style="margin-top:12px">Also: ${wrongPage} right answer${wrongPage === 1 ? "" : "s"} cited a different page than expected.</p>` : ""}
        <p class="panel-foot"><a class="text-btn" href="/results/${encodeURIComponent(report.meta.run_id)}/misses.csv" download>Download the miss log (CSV)</a></p>
      </section>`;
  }

  function topicsPanel(summary) {
    const topics = Object.entries(summary.by_topic || {});
    return `
      <section class="panel" aria-labelledby="topics-h">
        <header><h2 id="topics-h">By topic</h2><span class="meta">answerable and tricky</span></header>
        <table class="topics">
          <thead><tr><th>Topic</th><th class="n">Correct</th><th class="n">Rate</th></tr></thead>
          <tbody>
            ${topics.map(([t, v]) => `<tr><td>${esc(t)}</td><td class="n num">${v.correct} / ${v.questions}</td><td class="n num">${v.questions ? Math.round(100 * v.correct / v.questions) : 0}%</td></tr>`).join("")}
          </tbody>
        </table>
      </section>`;
  }

  function missesPanel(rows) {
    const sets = {
      all: rows.filter(isMiss),
      confident: rows.filter(isConfidentWrong),
      refused: rows.filter((r) => r.outcome === "wrongly_refused"),
    };
    const shown = sets[filter];
    const btn = (key, label) => `<button type="button" data-f="${key}" aria-pressed="${filter === key}">${label} (${sets[key].length})</button>`;
    return `
      <section class="panel span-12" aria-labelledby="misses-h">
        <header>
          <h2 id="misses-h">Misses</h2>
          <div class="filters" role="group" aria-label="Show">${btn("all", "All misses")}${btn("confident", "Confident wrong")}${btn("refused", "Wrongly refused")}</div>
        </header>
        ${shown.length ? `<div class="table-wrap"><table class="misses">
          <thead><tr><th>Question</th><th>Outcome</th><th>Why</th><th>It said</th><th>Expected</th></tr></thead>
          <tbody>
            ${shown.map((r) => `<tr id="row-${esc(r.id)}">
              <td class="qcell">${esc(r.question)}<span class="sub">${esc(r.id)} · ${esc(r.topic)}</span></td>
              <td class="out"><span class="pill ${OUTCOME[r.outcome].pill}">${OUTCOME[r.outcome].label}</span></td>
              <td class="why">${esc(reasonKey(r))}</td>
              <td class="said"><span class="clamp">${esc(r.answer || r.error)}</span></td>
              <td class="exp"><span class="clamp">${esc(r.expected_answer || "Not in the handbook.")}</span></td>
            </tr>`).join("")}
          </tbody>
        </table></div>` : '<p class="empty-box">No questions in this group for this run.</p>'}
      </section>`;
  }

  function runsPanel() {
    if (runs.length < 2) return "";
    const ordered = [...runs].sort((a, b) => a.finished_at.localeCompare(b.finished_at));
    const key = ordered[ordered.length - 1].answer_key;   // runs graded with another version of the questions are flagged
    const metric = (s, k) => s[k] ?? null;
    const delta = (cur, prev, goodUp) => {
      if (cur === null || prev === null) return '<span class="delta-flat">–</span>';
      const d = Math.round((cur - prev) * 10) / 10;
      if (d === 0) return '<span class="delta-flat">no change</span>';
      const good = goodUp ? d > 0 : d < 0;
      return `<span class="${good ? "delta-good" : "delta-bad"}">${d > 0 ? "+" : ""}${d}</span>`;
    };
    return `
      <section class="panel span-12" aria-labelledby="runs-h">
        <header><h2 id="runs-h">Runs</h2><span class="meta">each change measured on the same questions</span></header>
        <div class="table-wrap"><table class="runs">
          <thead><tr><th>Run</th><th>Finished</th><th class="n">Correct %</th><th class="n">Right page %</th><th class="n">Not covered %</th><th class="n">Confident wrong</th></tr></thead>
          <tbody>
            ${ordered.map((r, i) => {
              const s = r.summary, p = i ? ordered[i - 1].summary : null;
              return `<tr>
                <td>${esc(r.label)}<span class="sub">${esc(r.setup ? `${r.setup}: ${r.setup_description}` : r.search)}${r.answer_key === key ? "" : " · graded with an older version of the questions"}</span></td>
                <td>${fmtDate(r.finished_at)}</td>
                <td class="n num">${fmtPct(s.correct_pct)}%<span class="sub">${p ? delta(metric(s, "correct_pct"), metric(p, "correct_pct"), true) : "&nbsp;"}</span></td>
                <td class="n num">${fmtPct(s.right_page_pct)}%<span class="sub">${p ? delta(metric(s, "right_page_pct"), metric(p, "right_page_pct"), true) : "&nbsp;"}</span></td>
                <td class="n num">${fmtPct(s.correct_refusals_pct)}%<span class="sub">${p ? delta(metric(s, "correct_refusals_pct"), metric(p, "correct_refusals_pct"), true) : "&nbsp;"}</span></td>
                <td class="n num">${s.confident_wrong}<span class="sub">${p ? delta(s.confident_wrong, p.confident_wrong, false) : "&nbsp;"}</span></td>
              </tr>`;
            }).join("")}
          </tbody>
        </table></div>
      </section>`;
  }

  // ---------------------------------------------------------------- render
  function render() {
    const { meta, summary, rows } = report;
    const s = summary;
    $("#finding").textContent =
      `${meta.label}, ${fmtDate(meta.finished_at)}: ${s.correct} of ${s.answerable} answered correctly, ` +
      `${s.correct_refusals} of ${s.not_covered} correctly said "Not in the handbook", ` +
      `${s.confident_wrong} confident wrong answer${s.confident_wrong === 1 ? "" : "s"}.`;
    $("#run-stamp").textContent = `${meta.setup ? `Setup ${meta.setup} · ` : ""}${meta.model} · ${meta.search}, ${meta.top_k} passages · handbook ${String(meta.handbook_commit).slice(0, 7)}`;
    card.innerHTML = `
      ${kpis(s)}
      <div class="grid">
        ${unitsPanel(rows)}
        <div class="span-6 fill">${reasonsPanel(rows)}</div>
        <div class="span-6 fill">${topicsPanel(s)}</div>
        ${runsPanel()}
        <div class="span-12" id="misses-slot">${missesPanel(rows)}</div>
      </div>`;
    card.querySelectorAll(".cell").forEach((c) => c.addEventListener("click", () => pick(c.dataset.id)));
    wireFilters();
    const first = rows.find(isConfidentWrong) || rows.find(isMiss) || rows[0];
    if (first) pick(picked && rows.some((r) => r.id === picked) ? picked : first.id);
  }

  function wireFilters() {
    card.querySelectorAll(".filters button").forEach((b) => b.addEventListener("click", () => {
      filter = b.dataset.f;
      $("#misses-slot").innerHTML = missesPanel(report.rows);
      wireFilters();
    }));
  }

  function renderEmpty(message) {
    $("#finding").textContent = "No scorecard run yet.";
    card.innerHTML = `
      <section class="panel"><header><h2>No results yet</h2></header>
        <p class="empty-box">${esc(message)} In the project folder, run <code>uv run handbook score --label baseline</code>; it takes about an hour.</p>
      </section>`;
  }

  async function load(runId) {
    try {
      report = await getJSON(runId ? `/api/scorecard?run=${encodeURIComponent(runId)}` : "/api/scorecard");
      render();
    } catch (err) {
      if (err.status === 404) renderEmpty("The test questions haven't been run through the assistant yet.");
      else renderEmpty(`Couldn't load the scorecard (${err.message}).`);
    }
  }

  async function init() {
    try { runs = await getJSON("/api/runs"); } catch { runs = []; }
    if (runs.length > 1) {
      const sel = $("#run-select");
      const ordered = [...runs].sort((a, b) => b.finished_at.localeCompare(a.finished_at));
      sel.innerHTML = ordered.map((r) => `<option value="${esc(r.run_id)}">${esc(r.label)} · ${fmtDate(r.finished_at)}</option>`).join("");
      $("#run-pick").hidden = false;
      sel.addEventListener("change", () => load(sel.value));
      await load(ordered[0].run_id);
    } else {
      await load("");
    }
  }

  window.addEventListener("scroll", () => {
    document.querySelector(".topbar").classList.toggle("scrolled", window.scrollY > 4);
  }, { passive: true });
  init();
})();
