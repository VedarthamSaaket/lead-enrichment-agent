"use strict";

const $ = (selector) => document.querySelector(selector);

const ICONS = {
  download:
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M8 2v8m0 0L5 7m3 3 3-3M3 12.5h10"/></svg>',
  external:
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M6.5 3.5H3.8A1.3 1.3 0 0 0 2.5 4.8v7.4a1.3 1.3 0 0 0 1.3 1.3h7.4a1.3 1.3 0 0 0 1.3-1.3v-2.7M9.5 2.5h4v4M13.2 2.8 7 9"/></svg>',
};

const state = {
  meta: null,
  sample: null,
  job: null,
  pollTimer: null,
  renderedEvents: 0,
  cursorEl: null,
  polledAt: 0,
  polledElapsed: 0,
  downloadSource: { type: "sample" },
  running: false,
};

/* ---------- DOM helpers ---------- */

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function icon(markup, className) {
  const span = el("span", className);
  span.innerHTML = markup;
  return span;
}

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

async function fetchJSON(url, options) {
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.error || `request failed (${response.status})`);
  }
  return data;
}

/* ---------- formatting ---------- */

function formatCompactChars(value) {
  const n = Number(value) || 0;
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}

function formatTime(seconds) {
  const total = Math.max(0, Math.floor(seconds || 0));
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function initials(name) {
  const words = String(name || "").trim().split(/[\s_-]+/).filter(Boolean);
  if (!words.length) return "??";
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
  return (words[0][0] + words[words.length - 1][0]).toUpperCase();
}

function memberInitials(name) {
  const words = String(name || "").trim().split(/\s+/).filter(Boolean);
  return words.slice(0, 2).map((word) => word[0].toUpperCase()).join("") || "?";
}

function stepCategory(step) {
  const text = step.toLowerCase();
  if (text.includes("failed") || text.includes("error")) return "k-err";
  if (text.startsWith("note:") || text.includes("blocked") || text.includes("warning")) return "k-warn";
  if (text.startsWith("run started") || text.startsWith("headless")) return "k-crawl";
  if (text.startsWith("llm") || text.startsWith("re-extraction")) return "k-llm";
  if (text.startsWith("agent") || text.startsWith("tool") || text.startsWith("planner")) return "k-agent";
  if (text.startsWith("homepage") || text.startsWith("subpage") || text.startsWith("dynamic")) return "k-page";
  return "";
}

/* ---------- status + chips ---------- */

function setStatus(kind, text) {
  const holder = $("#runStatus");
  holder.classList.remove("running", "error", "success");
  if (kind) holder.classList.add(kind);
  $("#runStatusText").textContent = text;
}

function inputTokens() {
  return $("#domainsInput").value
    .replace(/,/g, " ")
    .split(/\s+/)
    .map((token) => token.trim().toLowerCase())
    .filter(Boolean);
}

function syncChips() {
  const tokens = inputTokens();
  document.querySelectorAll(".chip").forEach((chip) => {
    chip.classList.toggle("active", tokens.includes(chip.dataset.domain));
  });
}

/* ---------- trace ---------- */

function resetTrace() {
  clear($("#traceBody"));
  state.renderedEvents = 0;
  state.cursorEl = null;
}

function appendTraceEvents(events) {
  const body = $("#traceBody");
  if (state.cursorEl) {
    state.cursorEl.remove();
    state.cursorEl = null;
  }
  for (let i = state.renderedEvents; i < events.length; i += 1) {
    const event = events[i];
    const line = el("div", `trace-line ${stepCategory(event.step)}`);
    line.appendChild(el("span", "t", `+${Number(event.t).toFixed(1)}s`));
    const text = el("span", "s", event.step);
    line.appendChild(text);
    body.appendChild(line);
  }
  if (events.length > state.renderedEvents) {
    const last = body.lastElementChild;
    if (last) {
      state.cursorEl = el("span", "trace-cursor");
      last.lastElementChild.appendChild(state.cursorEl);
    }
  }
  state.renderedEvents = events.length;
  body.scrollTop = body.scrollHeight;
  const running = state.job && (state.job.status === "queued" || state.job.status === "running");
  if (!running) {
    if (state.cursorEl) {
      state.cursorEl.remove();
      state.cursorEl = null;
    }
  }
}

function updateTraceTimer() {
  if (!state.job || !state.polledAt) return;
  const delta = (performance.now() - state.polledAt) / 1000;
  const elapsed = state.polledElapsed + (state.running ? delta : 0);
  $("#traceTimer").textContent = formatTime(elapsed);
}

/* ---------- results rendering ---------- */

function kpiCard(label, value, sub, accent) {
  const card = el("div", "kpi");
  card.appendChild(el("div", "kpi-label", label));
  card.appendChild(el("div", `kpi-value${accent ? " accent" : ""}`, value));
  card.appendChild(el("div", "kpi-sub", sub || " "));
  return card;
}

function block(label, contentNode) {
  const wrapper = el("div", "info-block");
  wrapper.appendChild(el("div", "info-label", label));
  wrapper.appendChild(contentNode);
  return wrapper;
}

function confidenceWidget(score) {
  const value = score === null || score === undefined ? null : Math.max(0, Math.min(1, Number(score)));
  const wrap = el("div", "confidence");
  const radius = 22;
  const circumference = 2 * Math.PI * radius;
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 56 56");
  svg.setAttribute("width", "48");
  svg.setAttribute("height", "48");
  svg.setAttribute("class", "confidence-ring");
  const makeCircle = (stroke, dash) => {
    const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    circle.setAttribute("cx", "28");
    circle.setAttribute("cy", "28");
    circle.setAttribute("r", String(radius));
    circle.setAttribute("fill", "none");
    circle.setAttribute("stroke-width", "5");
    circle.setAttribute("class", stroke);
    if (dash) {
      circle.setAttribute("stroke-dasharray", `${(circumference * value).toFixed(1)} ${circumference.toFixed(1)}`);
    }
    return circle;
  };
  svg.appendChild(makeCircle("track", false));
  if (value !== null) svg.appendChild(makeCircle("value", true));
  wrap.appendChild(svg);
  const text = el("div", "confidence-text");
  text.appendChild(el("strong", "", value === null ? "—" : `${Math.round(value * 100)}%`));
  text.appendChild(el("span", "", "confidence"));
  wrap.appendChild(text);
  return wrap;
}

function leaderRow(member) {
  const row = el("div", "leader");
  row.appendChild(el("div", "leader-avatar", memberInitials(member.name)));
  const info = el("div", "leader-info");
  info.appendChild(el("span", "leader-name", member.name || "Unknown"));
  info.appendChild(el("span", "leader-role", member.role || ""));
  row.appendChild(info);
  const linkedin = String(member.linkedin_url || "");
  if (/^https:\/\/([a-z]{2,3}\.)?linkedin\.com\//i.test(linkedin)) {
    const link = el("a", "leader-link");
    link.href = linkedin;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.appendChild(el("span", "", "LinkedIn"));
    link.appendChild(icon(ICONS.external));
    row.appendChild(link);
  } else {
    row.appendChild(el("span", "leader-none", "no profile"));
  }
  return row;
}

function pageRow(page) {
  const row = el("li");
  const path = el("span", "url", page.url || "(unknown)");
  path.title = page.url || "";
  row.appendChild(path);
  const meta = el("span", "meta");
  if (page.error) {
    meta.appendChild(el("span", "err", `error: ${page.error}`));
  } else {
    const status = el("b", "", page.status_code ?? "—");
    meta.appendChild(status);
    meta.appendChild(el("span", "", ` · ${formatCompactChars(page.clean_chars)} clean / ${formatCompactChars(page.html_chars)} html`));
    if (page.blocked) meta.appendChild(el("span", " warn", " · blocked"));
  }
  row.appendChild(meta);
  return row;
}

function domainCard(report) {
  const company = report.company || {};
  const card = el("article", "domain-card");

  const head = el("div", "domain-head");
  head.appendChild(el("div", "company-mark", initials(company.company_name || report.domain)));
  const title = el("div", "company-name");
  title.appendChild(el("h3", "", company.company_name || report.domain));
  title.appendChild(el("span", "domain", report.domain));
  head.appendChild(title);
  head.appendChild(el("span", `status-pill ${report.status}`, report.status));
  head.appendChild(confidenceWidget(company.confidence_score));
  card.appendChild(head);

  const body = el("div", "domain-body");

  const overviewText = el("p", "info-text", company.company_overview || "No overview extracted.");
  overviewText.style.margin = "0";
  const overview = block("Company overview", overviewText);
  if (company.confidence_reason) {
    const reason = el("p", "info-empty", `Why ${Math.round((company.confidence_score || 0) * 100)}%: ${company.confidence_reason}`);
    reason.style.margin = "6px 0 0";
    reason.style.fontStyle = "normal";
    reason.style.fontSize = "11.5px";
    overview.appendChild(reason);
  }
  body.appendChild(overview);

  const audienceText = el("p", "info-text", company.target_audience || "No target audience extracted.");
  audienceText.style.margin = "0";
  body.appendChild(block("Target audience / ICP", audienceText));

  const emailTags = el("div", "tag-list");
  const emails = Array.isArray(company.contact_emails) ? company.contact_emails : [];
  if (emails.length) {
    emails.forEach((email) => emailTags.appendChild(el("span", "tag", email)));
    body.appendChild(block(`Contact emails · ${emails.length}`, emailTags));
  } else {
    body.appendChild(block("Contact emails", el("div", "info-empty", "No public emails found on the site.")));
  }

  const leaderList = el("div", "leader-list");
  const leaders = Array.isArray(company.leadership) ? company.leadership : [];
  if (leaders.length) {
    leaders.forEach((member) => leaderList.appendChild(leaderRow(member)));
    body.appendChild(block(`Leadership · ${leaders.length}`, leaderList));
  } else {
    body.appendChild(block("Leadership", el("div", "info-empty", "No named leadership identified.")));
  }

  card.appendChild(body);

  const pages = Array.isArray(report.pages) ? report.pages : [];
  const foot = el("div", "domain-foot");
  const metrics = el("div", "metrics");
  const metricsBits = [
    ["Pages", String(pages.length)],
    ["Tokens", Number(report.tokens_used || 0).toLocaleString()],
    ["Cost", `$${Number(report.estimated_cost_usd || 0).toFixed(6)}`],
    ["Time", `${Number(report.duration_seconds || 0).toFixed(1)}s`],
  ];
  metricsBits.forEach(([label, value], index) => {
    if (index) metrics.appendChild(el("span", "sep", "·"));
    const part = el("span");
    part.appendChild(el("b", "", `${label} `));
    part.appendChild(el("span", "", value));
    metrics.appendChild(part);
  });
  foot.appendChild(metrics);
  card.appendChild(foot);

  const traceDetails = document.createElement("details");
  traceDetails.className = "details";
  const steps = Array.isArray(report.steps) ? report.steps : [];
  const traceSummary = el("summary", "", `Agent trace · ${steps.length} steps`);
  traceDetails.appendChild(traceSummary);
  const stepsList = el("ol", "steps-list");
  steps.forEach((step, index) => {
    const li = el("li");
    li.appendChild(el("span", "idx", String(index + 1).padStart(2, "0")));
    li.appendChild(el("span", "", step));
    stepsList.appendChild(li);
  });
  traceDetails.appendChild(stepsList);
  card.appendChild(traceDetails);

  if (pages.length) {
    const pageDetails = document.createElement("details");
    pageDetails.className = "details";
    pageDetails.appendChild(el("summary", "", `Pages crawled · ${pages.length}`));
    const pagesList = el("ul", "pages-list");
    pages.forEach((page) => pagesList.appendChild(pageRow(page)));
    pageDetails.appendChild(pagesList);
    card.appendChild(pageDetails);
  }

  const errors = Array.isArray(report.errors) ? report.errors : [];
  const warnings = Array.isArray(report.warnings) ? report.warnings : [];
  if (errors.length || warnings.length) {
    const errorBlock = el("div", "errors-block");
    errors.forEach((message) => errorBlock.appendChild(el("div", "", `error · ${message}`)));
    warnings.forEach((message) => errorBlock.appendChild(el("div", "warn", `warn · ${message}`)));
    card.appendChild(errorBlock);
  }

  return card;
}

function renderResults(payload, options) {
  const { sourceLabel, isLive, jobId } = options;
  state.downloadSource = isLive && jobId ? { type: "job", id: jobId } : { type: "sample" };

  const root = $("#resultsRoot");
  clear(root);

  const totals = payload.totals || {};
  const results = Array.isArray(payload.results) ? payload.results : [];

  const head = el("div", "results-head");
  const title = el("div", "results-title");
  title.appendChild(el("h2", "", "Enriched leads"));
  title.appendChild(el("span", `source-pill${isLive ? " live" : ""}`, sourceLabel));
  head.appendChild(title);

  const actions = el("div", "results-actions");
  const jsonBtn = el("button", "btn-ghost");
  jsonBtn.type = "button";
  jsonBtn.appendChild(icon(ICONS.download));
  jsonBtn.appendChild(el("span", "", "JSON"));
  jsonBtn.addEventListener("click", () => download("json"));
  const csvBtn = el("button", "btn-ghost");
  csvBtn.type = "button";
  csvBtn.appendChild(icon(ICONS.download));
  csvBtn.appendChild(el("span", "", "CSV"));
  csvBtn.addEventListener("click", () => download("csv"));
  actions.appendChild(jsonBtn);
  actions.appendChild(csvBtn);
  head.appendChild(actions);
  root.appendChild(head);

  const companies = results.map((report) => report.company).filter(Boolean);
  const avgConfidence = companies.length
    ? companies.reduce((sum, company) => sum + Number(company.confidence_score || 0), 0) / companies.length
    : 0;
  const totalPages = results.reduce((sum, report) => sum + (Array.isArray(report.pages) ? report.pages.length : 0), 0);
  const totalDuration = results.reduce((sum, report) => sum + Number(report.duration_seconds || 0), 0);
  const ratio = Number(totals.context_compression_ratio || 0);

  const kpis = el("div", "kpi-grid");
  kpis.appendChild(
    kpiCard(
      "Domains",
      String(totals.domains ?? results.length),
      `${totals.ok ?? 0} ok · ${totals.partial ?? 0} partial · ${totals.failed ?? 0} failed`
    )
  );
  kpis.appendChild(kpiCard("Confidence", avgConfidence.toFixed(2), "avg across results", true));
  kpis.appendChild(kpiCard("Pages", String(totalPages), `${totalPages} crawled · ${totalDuration.toFixed(1)}s`));
  kpis.appendChild(kpiCard("Tokens", Number(totals.tokens_used || 0).toLocaleString(), "prompt + completion"));
  kpis.appendChild(
    kpiCard("Est. cost", `$${Number(totals.estimated_cost_usd || 0).toFixed(6)}`, "tracked per API call")
  );
  kpis.appendChild(
    kpiCard(
      "Context kept",
      `${(ratio * 100).toFixed(2)}%`,
      `${formatCompactChars(totals.html_chars_crawled)} → ${formatCompactChars(totals.clean_chars_extracted)} chars`,
      true
    )
  );
  root.appendChild(kpis);

  const list = el("div", "domain-list");
  results.forEach((report) => list.appendChild(domainCard(report)));
  root.appendChild(list);
}

function renderRunningPlaceholder(domains) {
  const root = $("#resultsRoot");
  clear(root);
  const head = el("div", "results-head");
  const title = el("div", "results-title");
  title.appendChild(el("h2", "", "Enriched leads"));
  title.appendChild(el("span", "source-pill live", "live run in progress"));
  head.appendChild(title);
  root.appendChild(head);
  const placeholder = el(
    "div",
    "results-placeholder",
    `The agent is enriching ${domains.join(" · ")} — crawl, compression and LLM extraction steps stream above. Results appear here when the run finishes.`
  );
  root.appendChild(placeholder);
}

/* ---------- downloads ---------- */

function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function download(kind) {
  const source = state.downloadSource;
  if (source.type === "job") {
    window.location.href = `/api/jobs/${source.id}/${kind}`;
    return;
  }
  const endpoint = kind === "json" ? "/api/sample" : "/api/sample/csv";
  try {
    const response = await fetch(endpoint);
    if (!response.ok) throw new Error("sample file unavailable");
    const blob = await response.blob();
    saveBlob(blob, kind === "json" ? "output.json" : "output.csv");
  } catch (error) {
    showError(error.message);
  }
}

/* ---------- job lifecycle ---------- */

function showError(message) {
  const banner = $("#errorBanner");
  banner.textContent = message;
  banner.classList.remove("hidden");
}

function hideError() {
  $("#errorBanner").classList.add("hidden");
  $("#errorBanner").textContent = "";
}

function setRunning(running) {
  state.running = running;
  const button = $("#runBtn");
  button.disabled = running;
  button.classList.toggle("loading", running);
  button.querySelector(".btn-label").textContent = running ? "Enriching…" : "Run enrichment";
}

function stopPolling() {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

function startPolling(jobId) {
  state.polledAt = performance.now();
  state.polledElapsed = 0;
  stopPolling();
  const poll = async () => {
    try {
      const job = await fetchJSON(`/api/jobs/${jobId}`);
      state.job = job;
      state.polledAt = performance.now();
      state.polledElapsed = Number(job.elapsed_seconds || 0);
      appendTraceEvents(job.events || []);
      updateTraceTimer();

      if (job.status === "completed") {
        stopPolling();
        setRunning(false);
        setStatus("success", `Completed in ${Number(job.elapsed_seconds || 0).toFixed(1)}s · outputs ready`);
        if (job.payload) {
          renderResults(job.payload, {
            sourceLabel: `live run · ${Number(job.elapsed_seconds || 0).toFixed(1)}s`,
            isLive: true,
            jobId: job.id,
          });
        }
        $("#traceCard").classList.add("hidden");
      } else if (job.status === "failed") {
        stopPolling();
        setRunning(false);
        setStatus("error", "Run failed");
        showError(job.error || "The run failed");
      } else {
        setStatus("running", `Agent running · ${formatTime(Number(job.elapsed_seconds || 0))}`);
      }
    } catch (error) {
      stopPolling();
      setRunning(false);
      setStatus("error", "Lost connection to the run");
      showError(error.message);
    }
  };
  poll();
  state.pollTimer = setInterval(poll, 500);
}

async function runEnrichment() {
  if (state.running) return;
  const raw = $("#domainsInput").value.trim();
  if (!raw) {
    setStatus("error", "Enter at least one company domain");
    $("#domainsInput").focus();
    return;
  }
  const domains = inputTokens();
  const maxPages = Number($("#maxPages").value);
  const enableSearch = $("#searchToggle").checked;

  hideError();
  setRunning(true);
  setStatus("running", "Starting run…");
  resetTrace();
  const traceCard = $("#traceCard");
  traceCard.classList.remove("hidden");
  $("#traceDomains").textContent = domains.join(" · ");
  $("#traceTimer").textContent = "00:00";
  renderRunningPlaceholder(domains);

  try {
    const job = await fetchJSON("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ domains: raw, max_pages: maxPages, enable_search: enableSearch }),
    });
    state.job = job;
    appendTraceEvents(job.events || []);
    startPolling(job.id);
  } catch (error) {
    setRunning(false);
    setStatus("error", "Could not start the run");
    showError(error.message);
  }
}

/* ---------- clipboard lockdown ---------- */

const BLOCKED_CLIPBOARD_EVENTS = ["copy", "cut", "paste", "contextmenu", "selectstart", "dragstart"];

function disableClipboard() {
  BLOCKED_CLIPBOARD_EVENTS.forEach((name) => {
    document.addEventListener(name, (event) => event.preventDefault(), true);
  });
  document.addEventListener(
    "keydown",
    (event) => {
      if (!(event.metaKey || event.ctrlKey)) return;
      const key = String(event.key || "").toLowerCase();
      if (["c", "x", "v", "a"].includes(key)) event.preventDefault();
    },
    true
  );
}

/* ---------- init ---------- */

function renderSample(payload) {
  renderResults(payload, {
    sourceLabel: "sample output · output.json",
    isLive: false,
    jobId: null,
  });
}

async function init() {
  disableClipboard();
  $("#runBtn").addEventListener("click", runEnrichment);
  $("#domainsInput").addEventListener("input", syncChips);
  document.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const domain = chip.dataset.domain;
      const tokens = inputTokens();
      const index = tokens.indexOf(domain);
      if (index >= 0) tokens.splice(index, 1);
      else tokens.push(domain);
      $("#domainsInput").value = tokens.join("\n");
      syncChips();
    });
  });
  document.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
      event.preventDefault();
      runEnrichment();
    }
  });
  setInterval(updateTraceTimer, 250);

  try {
    const [meta, sample] = await Promise.all([
      fetchJSON("/api/meta"),
      fetchJSON("/api/sample").catch(() => null),
    ]);
    state.meta = meta;
    const badge = $("#modelBadge");
    if (meta.configured) {
      badge.textContent = `${meta.provider} · ${meta.model}`;
    } else {
      badge.textContent = `${meta.provider} · not configured`;
      setStatus("error", meta.config_error || "LLM provider not configured");
    }
    if (typeof meta.max_pages === "number") {
      const clamped = Math.min(5, Math.max(1, meta.max_pages));
      $("#maxPages").value = String(clamped);
      if (![...$("#maxPages").options].some((option) => option.value === String(clamped))) {
        $("#maxPages").value = "5";
      }
    }
    $("#searchToggle").checked = Boolean(meta.enable_search);
    state.sample = sample;
    if (sample && sample.results) {
      renderSample(sample);
    } else {
      const root = $("#resultsRoot");
      clear(root);
      root.appendChild(
        el("div", "results-placeholder", "No sample output.json found — enter a domain and run the agent.")
      );
    }
    setStatus("", meta.configured ? "Ready" : "Configure an LLM provider in .env");
  } catch (error) {
    showError(error.message);
    setStatus("error", "Failed to load console metadata");
  }
}

document.addEventListener("DOMContentLoaded", init);
