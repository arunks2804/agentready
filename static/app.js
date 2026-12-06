const view = document.getElementById("view");
const tooltip = document.getElementById("tooltip");
const select = document.getElementById("service-select");
const PRIMARY = "payments-service";
let dimensions = [];
let services = [];
let current = PRIMARY;
let poll = null;

const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));
const dimLabel = (key) => dimensions.find((d) => d.key === key)?.label ?? key ?? "Unclassified";
const percent = (r) => (r.total ? Math.round((100 * r.completed) / r.total) : 0);
const when = (iso) => new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });

async function api(path, options = {}) {
  const response = await fetch(`/api${path}`, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "Request failed");
  return body;
}

const provenance = (kind) => {
  if (kind === "simulated") return `<span class="chip simulated" title="Prepared data. No real agent ran.">Simulated</span>`;
  if (kind === "agent") return `<span class="chip" title="Quoted by the Gap Analysis Agent. AgentReady confirmed the quote is in the file.">Gap Analysis Agent</span>`;
  if (kind === "rule") return `<span class="chip" title="The script found something missing and stopped before running any test.">Rule-based stop</span>`;
  return `<span class="chip" title="Observed by AgentReady on this run.">Measured</span>`;
};

function outcome(run) {
  if (!run) return `<span class="status"><i class="dot none"></i>Not measured</span>`;
  return run.status === "completed"
    ? `<span class="status"><i class="dot good"></i>Completed</span>`
    : `<span class="status"><i class="dot square bad"></i>Blocked</span>`;
}

const SEVERITY = { blocker: ["bad", "Blocker"], high: ["serious", "High"], medium: ["warn", "Medium"], low: ["none", "Low"] };
const severity = (key) => `<span class="status"><i class="dot square ${SEVERITY[key][0]}"></i>${SEVERITY[key][1]}</span>`;
const STATUS = {
  open: "Open", in_remediation: "In remediation", awaiting_verification: "Awaiting verification",
  reopened: "Reopened", verified: "Verified",
};

function tile(label, value, note) {
  return `<div class="card"><div class="muted">${esc(label)}</div><div class="tile-num">${esc(value)}</div>
    <div class="muted">${esc(note)}</div></div>`;
}

function historyChart(history) {
  const w = 620, h = 190, left = 34, right = 14, top = 14, bottom = 26;
  const x = (i) => left + (history.length > 1 ? (i * (w - left - right)) / (history.length - 1) : (w - left - right) / 2);
  const y = (v) => top + ((100 - v) * (h - top - bottom)) / 100;
  const grid = [0, 50, 100].map((v) => `<line x1="${left}" x2="${w - right}" y1="${y(v)}" y2="${y(v)}" stroke="var(--line)"/>
    <text x="${left - 6}" y="${y(v) + 4}" text-anchor="end" font-size="11" fill="var(--ink-3)">${v}</text>`).join("");
  const path = history.map((a, i) => `${i ? "L" : "M"}${x(i)},${y(a.score)}`).join(" ");
  const marks = history.map((a, i) => {
    const label = a.run_status === "completed" ? "completed" : a.run_status === "blocked" ? "blocked" : "not measured";
    const tip = `Run ${i + 1}: score ${a.score}, task ${label}`;
    const mark = a.run_status === "completed"
      ? `<circle cx="${x(i)}" cy="${y(a.score)}" r="6" fill="var(--good)" stroke="var(--surface)" stroke-width="2"/>`
      : a.run_status === "blocked"
        ? `<rect x="${x(i) - 5.5}" y="${y(a.score) - 5.5}" width="11" height="11" rx="2" fill="var(--critical)" stroke="var(--surface)" stroke-width="2"/>`
        : `<circle cx="${x(i)}" cy="${y(a.score)}" r="5" fill="var(--line-strong)"/>`;
    return `<g data-tip="${esc(tip)}">${mark}<circle cx="${x(i)}" cy="${y(a.score)}" r="16" fill="transparent"/>
      <text x="${x(i)}" y="${h - 8}" text-anchor="middle" font-size="11" fill="var(--ink-3)">${i + 1}</text></g>`;
  }).join("");
  return `<div class="chart"><svg viewBox="0 0 ${w} ${h}" role="img" aria-label="Readiness score and task outcome for each assessment">
      ${grid}<path d="${path}" fill="none" stroke="var(--accent)" stroke-width="2"/>${marks}</svg>
    <div class="legend"><span><i class="dot good"></i>Task completed</span><span><i class="dot square bad"></i>Task blocked</span><span>Line: readiness score, by assessment run</span></div>
    <details><summary>Table view</summary><div class="table-wrap"><table><thead><tr><th>Run</th><th>Trigger</th><th class="num">Score</th><th>Task</th></tr></thead>
      <tbody>${history.map((a, i) => `<tr><td>${i + 1}</td><td>${esc(a.trigger)}</td><td class="num">${a.score}</td><td>${esc(a.run_status ?? "not measured")}</td></tr>`).join("")}</tbody></table></div></details>
  </div>`;
}

const errorLine = (output) => output.split("\n").filter((line) => /^\w*Error/.test(line)).at(-1) ?? output.trim().split("\n").at(-1);

function evidenceList(evidence) {
  return `<ul class="evidence">${evidence.map((e) => `<li>${provenance(e.provenance)}
    ${e.ref ? `<code>${esc(e.ref)}${e.line ? `:${e.line}` : ""}</code>` : ""} ${esc(e.detail)}
    ${e.output ? `<details><summary>Command output</summary><pre>${esc(e.output)}</pre></details>` : ""}</li>`).join("")}</ul>`;
}

function jiraStatusColor(status) {
  const s = (status || "").toLowerCase();
  if (s === "accepted" || s === "done") return "var(--good)";
  if (s === "in progress") return "var(--accent)";
  if (s === "dev complete" || s === "qa complete" || s === "ready for qa") return "var(--warn)";
  if (s === "qa in progress") return "#a855f7";
  return "var(--ink-3)";
}

function findingCard(f, fixes = []) {
  const fix = fixes.find((x) => !x.applied && (x.check_id === f.check_id || f.evidence.some((e) => x.cites.includes(e.ref))));
  const actions = f.status === "verified" ? "" : `<div class="actions">
    ${f.status === "awaiting_verification"
      ? `<span class="muted">Fix submitted. Only a reassessment can close this.</span>`
      : fix ? `<button class="ghost" data-fix="${esc(fix.id)}">Simulate team fix</button>` : ""}
  </div>`;
  const jiraPill = f.jira_key ? `<button class="jira-pill" data-jira-key="${esc(f.jira_key)}" title="Open Jira ticket ${esc(f.jira_key)}">
      <span class="jira-logo">J</span>${esc(f.jira_key)}<span class="jira-badge" id="jira-badge-${esc(f.jira_key)}">…</span></button>` : "";
  const isAgent = f.source !== "script";
  const sourceChip = isAgent
    ? `<span class="chip" style="background:var(--accent);color:#fff;font-size:11px" title="Found by the Gap Analysis Agent">Agent</span>`
    : `<span class="chip" style="background:var(--ink-3);color:#fff;font-size:11px" title="Found by a static script check">Script</span>`;
  const ownerNote = `Owner: ${esc(f.owner_team)}${isAgent ? ` · ${f.certainty === "hypothesis" ? "Hypothesis" : "Confirmed"}` : ""}${f.reopen_count ? ` · reopened ${f.reopen_count}×` : ""}`;
  return `<article class="finding">
    <div class="finding-head"><span class="finding-title">${esc(f.title)}</span>
      <span class="status">${sourceChip} ${severity(f.severity)} <span class="chip">${STATUS[f.status]}</span>${jiraPill}</span></div>
    <div class="muted">${ownerNote}</div>
    ${f.explanation ? `<p style="margin-top:6px">${esc(f.explanation)}</p>` : ""}
    ${evidenceList(f.evidence)}
    <p style="margin-top:6px"><strong>Recommended:</strong> ${esc(f.recommendation)}</p>
    ${f.closure ? `<p class="muted" style="margin-top:2px"><strong>Closes when:</strong> ${esc(f.closure)}</p>` : ""}${actions}</article>`;
}

function runningBanner(run) {
  if (!run || run.status !== "running") return "";
  const modelLine = run.model === "Simulated" ? "Simulated run." : `${esc(run.model)}`;
  const stepCount = run.trace.length;
  const steps = run.trace.length
    ? `<ol class="trace" id="trace-live-steps" style="max-height:200px;overflow-y:auto;margin-top:10px;margin-bottom:0">${run.trace.map(e =>
        `<li><span class="muted">Step ${e.step}</span> ${e.tool ? `<code>${esc(e.tool)}</code>` : ""} ${e.args?.path ? `<span class="muted">${esc(e.args.path)}</span>` : ""}${e.args?.query ? `<span class="muted">${esc(e.args.query)}</span>` : ""}${e.args?.command ? `<span class="muted">${esc(e.args.command)}</span>` : ""}</li>`
      ).join("")}</ol>`
    : `<p class="muted" style="font-size:0.85em;margin-top:8px;margin-bottom:0">Loading the model…</p>`;
  return `<div class="card trace-live-card" role="status" id="trace-live-card">
    <div class="trace-live-head">
      <i class="spinner"></i>
      <div>
        <strong>${esc(run.title)}</strong>
        <span class="muted" style="margin-left:8px;font-size:0.85em">${modelLine}</span>
      </div>
      <span class="muted" style="margin-left:auto;font-size:0.82em;white-space:nowrap">${stepCount > 0 ? `${stepCount} step${stepCount !== 1 ? "s" : ""}` : ""}</span>
    </div>
    ${steps}
  </div>`;
}

function watch(run, refresh) {
  clearTimeout(poll);
  if (run?.status === "running") {
    requestAnimationFrame(() => {
      const steps = document.getElementById("trace-live-steps");
      if (steps) steps.scrollTop = steps.scrollHeight;
    });
    poll = setTimeout(refresh, 1500);
  }
}

const latestRun = (s, ...kinds) => s.agent_runs.find((r) => kinds.includes(r.kind));

async function startAgent(kind, sourceRunId) {
  await api(`/services/${encodeURIComponent(current)}/agent-runs`, {
    method: "POST", body: JSON.stringify({ kind, source_run_id: sourceRunId ?? null }),
  });
}

function bindFixes(refresh) {
  view.querySelectorAll("[data-fix]").forEach((button) => button.addEventListener("click", async () => {
    button.disabled = true;
    await api(`/services/${encodeURIComponent(current)}/fixes/${encodeURIComponent(button.dataset.fix)}/apply`, { method: "POST" });
    refresh();
  }));
}

function openJiraModal(story) {
  let modal = document.getElementById("jira-modal");
  if (!modal) {
    modal = document.createElement("div");
    modal.id = "jira-modal";
    modal.innerHTML = `<div class="jira-modal-backdrop"></div><div class="jira-modal-box" role="dialog" aria-modal="true"></div>`;
    document.body.appendChild(modal);
    modal.querySelector(".jira-modal-backdrop").addEventListener("click", () => modal.remove());
  }
  const color = jiraStatusColor(story.status);
  const latestComment = story.comments?.[0];
  modal.querySelector(".jira-modal-box").innerHTML = `
    <div class="jira-modal-head">
      <span class="jira-modal-key">${esc(story.key)}</span>
      <span class="jira-modal-status" style="background:${color};color:#fff">${esc(story.status)}</span>
      <a class="jira-modal-link" href="${esc(story.url)}" target="_blank" rel="noopener">View in Jira ↗</a>
      <button class="jira-modal-close" aria-label="Close">✕</button>
    </div>
    <h2 class="jira-modal-title">${esc(story.summary)}</h2>
    ${story.type ? `<div class="muted" style="margin-bottom:8px">${esc(story.type)}${story.priority ? ` · ${esc(story.priority)}` : ""}${story.assignee ? ` · ${esc(story.assignee)}` : ""}</div>` : ""}
    ${story.description ? `<p class="jira-modal-desc">${esc(story.description)}</p>` : ""}
    ${latestComment ? `<div class="jira-modal-comment"><div class="muted" style="margin-bottom:4px"><strong>${esc(latestComment.author)}</strong> commented</div><p>${esc(latestComment.text)}</p></div>` : ""}`;
  modal.querySelector(".jira-modal-close").addEventListener("click", () => modal.remove());
  document.addEventListener("keydown", function esc(e) { if (e.key === "Escape") { modal.remove(); document.removeEventListener("keydown", esc); } });
}

async function loadJiraStatuses(findings) {
  const keyed = findings.filter((f) => f.jira_key);
  await Promise.allSettled(keyed.map(async (f) => {
    const badge = document.getElementById(`jira-badge-${f.jira_key}`);
    const pill = badge?.closest(".jira-pill");
    if (!badge) return;
    try {
      const story = await api(`/jira/stories/${encodeURIComponent(f.jira_key)}`);
      badge.textContent = story.status || "?";
      badge.style.background = jiraStatusColor(story.status);
      badge.style.color = "#fff";
      if (pill) pill.addEventListener("click", () => openJiraModal(story));
    } catch {
      badge.textContent = "error";
    }
  }));
}

function showError(error) {
  const box = document.getElementById("action-error");
  if (box) box.textContent = error.message;
}

function codingSummary(run) {
  if (!run) return `<div class="stat">Not run</div><p class="muted">No coding agent has attempted a task on this service yet.</p>`;
  if (run.status === "running") return `<div class="stat">Running</div>`;
  if (run.status === "error" || run.status === "interrupted") return `<div class="stat">No result</div><p class="muted">${esc(run.error ?? "The run was interrupted.")}</p>`;
  const v = run.result;
  return `<div class="stat">${run.status === "passed" ? "Passed" : "Failed"}</div>
    <p>${esc(v.task.id)}: ${esc(v.task.title)}</p>
    <p class="muted">${v.simulated ? `${provenance("simulated")} Prepared result. No coding agent or tests ran.` : `Attempted by ${esc(run.model)}. ${v.tests_ran} tests ran. Measured by AgentReady from the code and tests, not from the agent's report.`}</p>`;
}

async function renderReadiness() {
  const s = await api(`/services/${encodeURIComponent(current)}`);
  const assessed = s.history.length > 0;
  const active = s.agent_runs.find((r) => r.status === "running");
  const coding = latestRun(s, "coding");
  const lastGap = latestRun(s, "gap");
  const open = s.findings.filter((f) => f.status !== "verified");
  const groups = dimensions.map((d) => ({ ...d, rows: s.checks.filter((c) => c.dimension === d.key) }));
  const scorePct = s.checks_total ? Math.round(100 * s.checks_passed / s.checks_total) : 0;
  const scoreBadgeColor = !assessed ? "" : scorePct >= 80 ? "var(--good)" : scorePct >= 50 ? "var(--warning)" : "var(--critical)";
  const scoreBadge = assessed
    ? `<span style="display:inline-flex;align-items:center;gap:6px;margin-top:6px;font-size:14px;font-weight:600;color:${scoreBadgeColor}">
        <i class="dot" style="background:${scoreBadgeColor}"></i>${s.checks_passed}/${s.checks_total} checks passing · ${open.length} open finding${open.length !== 1 ? "s" : ""}</span>`
    : "";
  view.innerHTML = `
    <div class="page-head"><div><div class="eyebrow">Service readiness</div><h1>${esc(s.name)}</h1>
      ${scoreBadge}
      <p class="sub" style="margin-top:4px">Is this service ready for AI coding agents before stories are assigned to them?</p></div>
      <div class="page-actions">
        ${assessed ? `<button class="ghost" id="reassess" ${active ? "disabled" : ""}>Reassess</button>
          ${!active && !s.agent_runs.some((r) => r.kind === "gap" && r.status === "completed") ? `<button class="ghost" id="run-gap" ${active ? "disabled" : ""}>Run Gap Agent</button>` : ""}
          <a href="#/findings"><button class="ghost" tabindex="-1">Review Findings</button></a>
          <a href="#/coding"><button tabindex="-1">Validate with Coding Agent</button></a>`
        : `<button id="assess" ${active ? "disabled" : ""}>Assess Readiness</button>`}
      </div></div>
    <div class="error" id="action-error" role="alert"></div>
    <section class="card" style="margin-bottom:16px"><dl class="facts">
      <div><dt>Owner</dt><dd>${esc(s.team)}</dd></div>
      <div><dt>Repository</dt><dd>${s.kind === "sample" ? `samples/repos/${esc(s.id)}` : s.github_url ? `<a href="${esc(s.github_url)}" target="_blank" rel="noopener">${esc(s.github_url.replace("https://github.com/", ""))}</a>` : esc(s.path)}</dd></div>
      <div><dt>Readiness criteria</dt><dd>17 script checks, 8 dimensions</dd></div>
      <div><dt>Last assessed</dt><dd>${s.assessed_at ? esc(when(s.assessed_at)) : "Not yet"}</dd></div>
    </dl></section>
    ${assessed ? `
    <section class="split">
      <div class="card"><div class="muted">Readiness checks</div>
        <div class="stat">${s.checks_passed} of ${s.checks_total}</div>
        <p class="muted">Script checks passed. Passing shows a thing exists, not that it is correct or sufficient.</p></div>
      <div class="card"><div class="muted">Open findings</div>
        <div class="stat">${open.length}</div>
        <p class="muted">${open.filter((f) => f.source !== "script").length} from the Gap Analysis Agent, ${open.filter((f) => f.source === "script").length} from scripts. ${s.findings.length - open.length} closed.</p></div>
      <div class="card"><div class="muted">Gap analysis</div>${(() => {
        if (!lastGap) return `<div class="stat">Not run</div><p class="muted">Gap Analysis Agent hasn't run yet.</p>`;
        const gapDot = lastGap.status === "completed" ? "good" : "square bad";
        const gapLabel = lastGap.status === "completed" ? "Completed" : lastGap.status === "running" ? "Running" : lastGap.status.charAt(0).toUpperCase() + lastGap.status.slice(1);
        const agentFindings = open.filter((f) => f.source !== "script").length;
        const gapTime = lastGap.finished_at ? when(lastGap.finished_at) : lastGap.started_at ? when(lastGap.started_at) : "";
        return `<div class="stat" style="display:flex;align-items:center;gap:8px"><i class="dot ${gapDot}"></i>${gapLabel}</div>
          <p class="muted">${gapTime ? `Last run ${gapTime}.` : ""} ${agentFindings} open finding${agentFindings !== 1 ? "s" : ""} from agent. <a href="#/runs">View history →</a></p>`;
      })()}</div>
      <div class="card" style="grid-column:1/-1"><div class="muted">Coding task</div>${codingSummary(coding)}</div>
    </section>
    <section class="card"><h2>Readiness criteria</h2>
      ${groups.filter((g) => g.rows.length).map((g) => {
        const dimPassing = g.rows.filter((c) => c.passed).length;
        const dimTotal = g.rows.length;
        const dimColor = dimPassing === dimTotal ? 'var(--good)' : dimPassing === 0 ? 'var(--critical)' : 'var(--warning)';
        return `<div class="check-group"><h3 style="display:flex;align-items:center;justify-content:space-between;gap:8px">${esc(g.label)}<span style="font-size:11px;font-weight:600;padding:1px 8px;border-radius:99px;border:1px solid ${dimColor};color:${dimColor};flex:none">${dimPassing}/${dimTotal}</span></h3>
        ${g.rows.map((c) => `<div class="check-row"><span class="check-mark ${c.passed ? "ok" : "no"}">${c.passed ? "✓" : "✕"}</span>
          <div>${esc(c.title)}<div class="muted">${esc(c.evidence[0]?.detail ?? "")}</div></div></div>`).join("")}</div>`;
      }).join("")}
    </section>` : `
    <section class="card"><h2>Not assessed yet</h2>
      <p class="muted">Assess Readiness runs the script checks, then the Gap Analysis Agent reviews what scripts cannot judge. Every issue appears at once.</p></section>`}`;
  const assess = async () => {
    try {
      await api(`/services/${encodeURIComponent(current)}/assess`, { method: "POST" });
      if (!assessed && s.kind === "sample" && s.coding_task) await startAgent("gap");
      else if (assessed && s.findings.some((f) => f.source !== "script" && f.status !== "verified")) await startAgent("recheck");
    } catch (error) { showError(error); }
    renderReadiness();
  };
  document.getElementById("assess")?.addEventListener("click", assess);
  document.getElementById("reassess")?.addEventListener("click", assess);
  document.getElementById("run-gap")?.addEventListener("click", async () => {
    try { await startAgent("gap"); renderReadiness(); } catch (error) { showError(error); }
  });
}


async function renderFindings() {
  const s = await api(`/services/${encodeURIComponent(current)}`);
  const assessed = s.history.length > 0;
  const open = s.findings.filter((f) => f.status !== "verified");
  const closed = s.findings.filter((f) => f.status === "verified");
  const active = s.agent_runs.find((r) => r.status === "running");
  const hasOpenAgent = open.some((f) => f.source !== "script");
  const agentCount = open.filter((f) => f.source !== "script").length;
  const scriptCount = open.filter((f) => f.source === "script").length;
  const jiraCount = open.filter((f) => f.jira_key).length;

  // Group open findings by dimension, in canonical order
  const dimGroups = dimensions.map((d) => {
    const checks = s.checks.filter((c) => c.dimension === d.key);
    const findings = open.filter((f) => f.dimension === d.key);
    return { ...d, checks, findings, passing: checks.filter((c) => c.passed).length };
  }).filter((g) => g.findings.length > 0);

  const uncatFindings = open.filter((f) => !dimensions.find((d) => d.key === f.dimension));

  const dimSection = (g) => {
    const total = g.checks.length;
    const failing = total - g.passing;
    const ratio = total ? `${g.passing} of ${total} script checks pass${failing > 0 ? ` · <strong>${failing} failing</strong>` : " ✓"}` : "";
    return `<section class="card" style="margin-bottom:16px">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
        <h2 style="margin:0">${esc(g.label)}</h2>
        <span class="muted" style="font-size:0.82em">${ratio}</span>
      </div>
      ${g.findings.map((f) => findingCard(f, s.fixes)).join("")}
    </section>`;
  };

  view.innerHTML = `<div class="page-head"><div><div class="eyebrow">${esc(s.name)}</div><h1>Findings</h1>
      <p class="sub">${!assessed ? "No assessment run yet." : `${open.length} open — <strong>${agentCount} from Agent</strong>${jiraCount ? ` (${jiraCount} Jira ticket${jiraCount !== 1 ? "s" : ""})` : ""}, <strong>${scriptCount} from scripts</strong> · ${closed.length} closed`}</p></div>
      <div class="page-actions">
        ${hasOpenAgent && !active ? `<button class="ghost" id="run-fix">Run Fix Agent</button>` : ""}
        <a href="#/"><button tabindex="-1">${assessed ? "Reassess" : "Go to Readiness"}</button></a>
      </div></div>
    ${!assessed ? `<section class="card"><h2>No assessment yet</h2>
      <p class="muted">Run an assessment on the Readiness page first. The Gap Analysis Agent will surface findings here once it has run.</p>
      <div style="margin-top:12px"><a href="#/"><button>Go to Readiness</button></a></div></section>` :
      `${dimGroups.map(dimSection).join("")}
      ${uncatFindings.length ? `<section class="card" style="margin-bottom:16px"><h2>Uncategorised</h2>${uncatFindings.map((f) => findingCard(f, s.fixes)).join("")}</section>` : ""}
      ${!open.length ? `<section class="card"><p class="muted">No open findings.</p></section>` : ""}`}
    ${closed.length ? `<section class="card"><h2>Closed (${closed.length})</h2><p class="muted">Proved by reassessment.</p>
      ${closed.map((f) => `<div class="check-row"><span class="check-mark ok">✓</span><div>${esc(f.title)}<div class="muted">${esc(dimLabel(f.dimension))} · ${f.source !== "script" ? "Agent" : "Script"}${f.jira_key ? ` · ${esc(f.jira_key)}` : ""}</div></div></div>`).join("")}</section>` : ""}`;
  document.getElementById("run-fix")?.addEventListener("click", async () => {
    try { await startAgent("fix"); renderFindings(); } catch (error) { showError(error); }
  });
  bindFixes(renderFindings);
  loadJiraStatuses(s.findings);
}

function diffBlock(diff) {
  const lines = diff.split("\n").map((line) => {
    const kind = line.startsWith("+") && !line.startsWith("+++") ? "add" : line.startsWith("-") && !line.startsWith("---") ? "del" : "";
    return `<span class="${kind}">${esc(line)}</span>`;
  });
  return `<pre class="diff">${lines.join("\n")}</pre>`;
}

function traceList(trace) {
  return `<ol class="trace">${trace.map((e) => `<li><div><span class="muted">Step ${e.step}</span> ${e.tool ? `<code>${esc(e.tool)}</code>` : "No tool call"}
      ${e.args?.path ? `<span class="muted">${esc(e.args.path)}</span>` : ""}${e.args?.command ? `<span class="muted">${esc(e.args.command)}</span>` : ""}</div>
    <details><summary>Details</summary><pre>${esc(e.result ?? e.note ?? "")}</pre></details></li>`).join("")}</ol>`;
}

function resultCards(run) {
  const v = run.result;
  if (!v.checks) return "";
  return `<section class="split">
    <div class="card"><h2>Checks ${v.simulated ? provenance("simulated") : ""}</h2>
      ${v.checks.map((c) => `<div class="check-row"><span class="check-mark ${c.passed ? "ok" : "no"}">${c.passed ? "✓" : "✕"}</span><div>${esc(c.name)}</div></div>`).join("")}
      <p class="muted" style="margin-top:8px">The agent said: ${v.self_report ? `“${esc(v.self_report.summary)}”` : "nothing. It never finished."}</p>
      <details><summary>Test output</summary><pre>${esc(v.test_output)}</pre></details></div>
    <div class="card"><h2>Changed files (${v.changed_files.length})</h2>
      ${v.changed_files.length ? `<p class="muted">${v.changed_files.map(esc).join(", ")}</p>${diffBlock(v.diff)}` : `<p class="muted">The agent changed nothing.</p>`}</div>
  </section>`;
}

async function renderCoding() {
  const [s, status] = await Promise.all([api(`/services/${encodeURIComponent(current)}`), api("/llm")]);
  const simulated = status.settings.mode === "simulated";
  const task = s.coding_task;
  const run = latestRun(s, "coding");
  const active = s.agent_runs.find((r) => r.status === "running");
  const diagnosis = s.agent_runs.find((r) => r.kind === "diagnose" && r.source_run_id === run?.id);
  const blocked = active || (!simulated && (!status.connected || !status.sandbox));
  view.innerHTML = `<div class="page-head"><div><div class="eyebrow">${esc(s.name)}</div><h1>Coding task validation</h1>
      <p class="sub">${simulated ? "Simulated results, until the real Coding Agent is reliable." : "A real local model attempts one small task in an isolated copy. The result applies to this task, model and setup only."}</p></div>
      <div class="page-actions">
        ${task && run?.status !== "passed" ? `<button id="validate" ${blocked ? "disabled" : ""}>${run ? "Retry" : "Validate with Coding Agent"}</button>` : ""}
        ${!simulated && run?.status === "failed" && !diagnosis ? `<button class="ghost" id="diagnose" ${active ? "disabled" : ""}>Diagnose failure</button>` : ""}
      </div></div>
    <div class="error" id="action-error" role="alert"></div>
    ${!simulated && !status.connected ? `<div class="callout">Ollama is not reachable. ${esc(status.error)}</div>` : ""}
    ${task ? "" : `<div class="callout">This service has no coding task.</div>`}
    ${task ? `<section class="split">
      <div class="card"><div class="muted">Task</div><h2>${esc(task.id)}: ${esc(task.title)}</h2><p style="margin-top:6px">${esc(task.description)}</p></div>
      <div class="card"><div class="muted">Outcome</div>${codingSummary(run)}</div>
    </section>` : ""}
    ${run ? resultCards(run) : ""}
    ${!simulated && diagnosis && diagnosis.status !== "running" ? `<section class="card" style="margin-bottom:16px"><h2>Diagnosis</h2>
      <p class="muted">Routed to ${diagnosis.result.route === "script" ? "a known-pattern script" : `the Gap Analysis Agent (${esc(diagnosis.model)})`}.</p>
      ${(diagnosis.result.outcomes ?? []).map((o) => `<div class="check-row"><span></span><div>${o.action === "updated" ? "Added evidence to" : "Opened"} a finding: <a href="#/findings">${esc(o.title)}</a></div></div>`).join("") || `<p>No repository cause found. This looks like the model's own mistake.</p>`}
    </section>` : ""}
    <p class="muted" style="margin-top:8px;font-size:0.85em">Full trace available on the <a href="#/runs/coding">Runs page</a> — click any row to expand.</p>`;
  const launch = (id, kind, source) => document.getElementById(id)?.addEventListener("click", async () => {
    try { await startAgent(kind, source); renderCoding(); } catch (error) { showError(error); }
  });
  launch("validate", "coding");
  launch("diagnose", "diagnose", run?.id);
}

function copyButton(cmd) {
  const encoded = JSON.stringify(cmd).replace(/"/g, '&quot;');
  return `<button class="ghost" style="font-size:11px;padding:0 8px;min-height:0;height:22px;margin-left:8px;vertical-align:middle" onclick="navigator.clipboard.writeText(${encoded}).then(()=>{this.textContent='Copied!';setTimeout(()=>this.textContent='Copy',1500)})">Copy</button>`;
}

async function renderSettings() {
  const status = await api("/llm");
  const f = status.settings;
  const providerLabels = status.provider_labels || {};
  const allProviders = status.providers || {};
  const rateLimits = status.rate_limits || {};
  const profiles = status.model_profiles || {};
  const number = (name, label) => `<label>${label}<input type="number" name="${name}" value="${f[name]}" required></label>`;
  const allowed = new Set(f.allowed_models || []);

  function rateTag(providerKey) {
    const rpm = rateLimits[providerKey];
    return rpm ? `<span class="muted" style="font-size:0.8em;margin-left:6px">${rpm} RPM cap enforced</span>` : "";
  }

  function routerTag(name, task) {
    const p = profiles[name] || {};
    const dim = task === "gap" ? "reasoning" : "coding";
    const stars = "●".repeat(p[dim] || 1) + "○".repeat(3 - (p[dim] || 1));
    return `<span title="${dim}: ${p[dim] || "?"}/3  speed: ${p.speed || "?"}/3" style="font-size:0.75em;letter-spacing:-1px;color:var(--accent)">${stars}</span>`;
  }

  function modelPool(providerKey, currentAllowed) {
    // Use all_available_models (cross-provider) when available; fall back to single-provider list
    const allAvail = status.all_available_models;
    const models = (allAvail && allAvail.length)
      ? allAvail
      : (allProviders[providerKey] || []);
    if (!models.length) return `<p class="muted">No models configured. Add a provider API key in Keychain to enable cross-provider routing.</p>`;
    const ca = new Set(currentAllowed);
    return `<div class="wide" style="display:flex;flex-direction:column;gap:6px;margin-top:4px">
      <p class="muted" style="margin:0">Router picks the best model across all configured providers. Enable the ones you want in the pool.</p>
      ${models.map((m) => `<div style="display:flex;align-items:center;gap:10px">
        <input type="checkbox" name="allowed_models" value="${esc(m.name)}" ${!ca.size || ca.has(m.name) ? "checked" : ""} style="cursor:pointer;width:16px;height:16px;flex-shrink:0">
        <span style="flex:1;font-size:13px">${esc(m.label || m.name)}</span>
        ${m.provider ? `<span style="font-size:0.75em;color:var(--muted);background:var(--surface-2,#f0f0f0);padding:1px 5px;border-radius:3px">${esc(m.provider)}</span>` : ""}
        <span style="white-space:nowrap;font-size:0.8em;color:var(--ink-2)">${routerTag(m.name, "gap")} gap &nbsp;${routerTag(m.name, "coding")} coding</span>
      </div>`).join("")}
    </div>`;
  }

  const keychainKeys = status.keychain_keys || {};
  const hasLangsmith = !!status.langsmith_key;

  function keychainBadge(providerKey) {
    const stored = keychainKeys[providerKey];
    return stored
      ? `<span style="font-size:0.8em;color:var(--green,#2a9d5c);margin-left:6px">● key in Keychain</span>`
      : `<span style="font-size:0.8em;color:var(--ink-2);margin-left:6px">○ not in Keychain</span>`;
  }

  function providerFields(providerKey) {
    const isOllama = providerKey === "ollama";
    const isBedrock = providerKey === "bedrock";
    const isKeychain = providerKey === "nvidia" || providerKey === "groq";
    const needsManualKey = !isOllama && !isBedrock && !isKeychain;
    return `
      <div id="field-ollama-url" style="display:${isOllama ? "contents" : "none"}">
        <label class="wide">Ollama base URL<input name="base_url" value="${esc(f.base_url || "http://localhost:11434")}"></label>
      </div>
      <div id="field-keychain-status" style="display:${isKeychain ? "block" : "none"};margin:4px 0 8px">
        <div class="key-row" style="display:flex;align-items:center;gap:8px;margin-bottom:6px">
          <span style="width:52px;font-size:0.85em;flex-shrink:0">NVIDIA</span>
          <input id="key-nvidia" type="password" placeholder="Paste NVIDIA NIM key…" autocomplete="off" style="flex:1;padding:5px 8px;border:1px solid var(--line);border-radius:4px;font-size:13px;background:var(--surface);color:var(--ink)">
          ${keychainBadge("nvidia")}
          <button type="button" class="ghost" style="font-size:12px;padding:0 10px;min-height:0;height:28px" id="save-key-nvidia">Save</button>
        </div>
        <div class="key-row" style="display:flex;align-items:center;gap:8px">
          <span style="width:52px;font-size:0.85em;flex-shrink:0">Groq</span>
          <input id="key-groq" type="password" placeholder="Paste Groq key…" autocomplete="off" style="flex:1;padding:5px 8px;border:1px solid var(--line);border-radius:4px;font-size:13px;background:var(--surface);color:var(--ink)">
          ${keychainBadge("groq")}
          <button type="button" class="ghost" style="font-size:12px;padding:0 10px;min-height:0;height:28px" id="save-key-groq">Save</button>
        </div>
      </div>
      <div id="field-api-key" style="display:${needsManualKey ? "contents" : "none"}">
        <label class="wide">API key<input name="api_key" type="password" value="${esc(f.api_key || "")}" placeholder="Paste your key here" autocomplete="off"></label>
      </div>
      <div id="field-aws-region" style="display:${isBedrock ? "contents" : "none"}">
        <label class="wide">AWS region<input name="aws_region" value="${esc(f.aws_region || "us-east-1")}"></label>
      </div>`;
  }

  const curProvider = f.provider || "nvidia";
  const connStatus = status.connected
    ? `<span class="status"><i class="dot good"></i>Connected</span>`
    : `<span class="status"><i class="dot square bad"></i>Not connected — ${esc(status.error || "")}</span>`;

  const connectedProviders = Object.entries(keychainKeys)
    .filter(([, v]) => v)
    .map(([k]) => k.toUpperCase());
  const crossProviderNote = connectedProviders.length > 1
    ? `<p class="muted" style="margin-top:6px">Cross-provider routing active — router picks from <strong>${connectedProviders.join(" + ")}</strong> automatically.</p>`
    : connectedProviders.length === 1
    ? `<p class="muted" style="margin-top:6px">Only <strong>${connectedProviders[0]}</strong> configured. Add a second provider key to enable cross-provider routing.</p>`
    : "";

  view.innerHTML = `<div class="page-head"><div><h1>Settings</h1>
      <p class="sub">Configure providers — the router picks the best model across all configured providers automatically per task.</p></div></div>
    <section class="card" style="margin-bottom:16px"><h2>Connection</h2>
      <p id="conn-status">${connStatus}</p>
      ${crossProviderNote}
      <p class="muted">Execution sandbox: ${status.sandbox ? "available" : "unavailable, so coding runs are refused"}.</p></section>
    <section class="card"><h2>Agents</h2>
      <form class="settings-form" id="settings">
        <label class="wide">Agent mode<select name="mode"><option value="simulated" ${f.mode === "simulated" ? "selected" : ""}>Simulation</option><option value="real" ${f.mode === "real" ? "selected" : ""}>Real agents (uses LLM)</option></select></label>
        <label class="wide">LLM provider${rateTag(curProvider)}<select name="provider" id="provider-select">
          ${Object.entries(providerLabels).map(([k, v]) => `<option value="${esc(k)}" ${k === curProvider ? "selected" : ""}>${esc(v)}</option>`).join("")}
        </select></label>
        <div id="provider-fields">${providerFields(curProvider)}</div>
        <div class="wide" id="model-pool-wrap"><h3 style="margin:16px 0 4px;font-size:0.95em">Model pool</h3>${modelPool(curProvider, f.allowed_models || [])}</div>
        ${number("timeout_s", "Model call timeout (seconds)")}${number("run_budget_s", "Run time budget (seconds)")}
        ${number("num_ctx", "Context budget (tokens)")}${number("num_predict", "Reply budget (tokens)")}
        ${number("gap_max_steps", "Gap Analysis Agent step limit")}${number("coding_max_steps", "Coding Agent step limit")}
        ${number("test_timeout_s", "Test timeout (seconds)")}
        <div class="wide actions"><button>Save settings</button><span class="muted" id="saved" role="status"></span></div>
      </form><div class="error" id="settings-error" role="alert"></div></section>
    <section class="card"><h2>Observability</h2>
      <p class="muted" style="font-size:0.9em;margin-bottom:12px">LangSmith traces every agent run — tool calls, LLM inputs/outputs, token usage. Each run shows a "View ↗" link on the Readiness page.</p>
      <div style="display:flex;align-items:center;gap:8px">
        <span style="width:72px;font-size:0.85em;flex-shrink:0">LangSmith</span>
        <input id="key-langsmith" type="password" placeholder="Paste LangSmith API key…" autocomplete="off" style="flex:1;padding:5px 8px;border:1px solid var(--line);border-radius:4px;font-size:13px;background:var(--surface);color:var(--ink)">
        ${hasLangsmith
          ? `<span style="font-size:0.8em;color:var(--green,#2a9d5c);white-space:nowrap">● saved</span>`
          : `<span style="font-size:0.8em;color:var(--ink-2);white-space:nowrap">○ not set</span>`}
        <button type="button" class="ghost" style="font-size:12px;padding:0 10px;min-height:0;height:28px" id="save-key-langsmith">Save</button>
      </div>
      <p class="muted" style="font-size:0.8em;margin-top:8px">Get your API key at <a href="https://smith.langchain.com" target="_blank" rel="noopener">smith.langchain.com</a> → Settings → API Keys</p>
    </section>
    <section class="card danger-zone"><h2>Danger zone</h2>
      <p class="muted" style="font-size:0.9em;margin-bottom:12px">Resets all registered services, run history, and findings to the baseline demo state. This cannot be undone.</p>
      <button class="ghost danger" id="reset-btn">Reset demo data</button>
    </section>`;

  async function saveKey(provider, inputId, btnId) {
    const input = document.getElementById(inputId);
    const btn = document.getElementById(btnId);
    const key = input.value.trim();
    if (!key) { input.focus(); return; }
    const orig = btn.textContent;
    btn.disabled = true; btn.textContent = "Saving…";
    try {
      await api("/keys", { method: "POST", body: JSON.stringify({ provider, key }) });
      btn.textContent = "Saved!";
      input.value = "";
      // Refresh page to update badges
      setTimeout(() => renderSettings(), 800);
    } catch (err) {
      btn.textContent = orig; btn.disabled = false;
      alert("Could not save key: " + err.message);
    }
  }
  document.getElementById("save-key-nvidia")?.addEventListener("click", () => saveKey("nvidia", "key-nvidia", "save-key-nvidia"));
  document.getElementById("save-key-groq")?.addEventListener("click", () => saveKey("groq", "key-groq", "save-key-groq"));
  document.getElementById("save-key-langsmith")?.addEventListener("click", () => saveKey("langsmith", "key-langsmith", "save-key-langsmith"));

  document.getElementById("reset-btn").addEventListener("click", async () => {
    if (!confirm("Reset the demo to its baseline? Registered services and history will be removed.")) return;
    await api("/demo/reset", { method: "POST" });
    current = PRIMARY;
    await loadServices();
    location.hash = "#/";
    route();
  });

  document.getElementById("provider-select").addEventListener("change", (e) => {
    const prov = e.target.value;
    const isKeychain = prov === "nvidia" || prov === "groq";
    document.getElementById("field-ollama-url").style.display = prov === "ollama" ? "contents" : "none";
    document.getElementById("field-keychain-status").style.display = isKeychain ? "block" : "none";
    document.getElementById("field-api-key").style.display = (!isKeychain && prov !== "ollama" && prov !== "bedrock") ? "contents" : "none";
    document.getElementById("field-aws-region").style.display = prov === "bedrock" ? "contents" : "none";
    document.getElementById("model-pool-wrap").innerHTML =
      `<h3 style="margin:16px 0 4px;font-size:0.95em">Model pool</h3>${modelPool(prov, [])}`;
    const label = document.querySelector("label.wide select[name=provider]");
    const tag = label ? label.closest("label") : null;
    if (tag) {
      const old = tag.querySelector(".muted[style]");
      if (old) old.remove();
      const rpm = rateLimits[prov];
      if (rpm) {
        const span = document.createElement("span");
        span.className = "muted";
        span.style.cssText = "font-size:0.8em;margin-left:6px";
        span.textContent = `${rpm} RPM cap enforced`;
        tag.insertBefore(span, tag.querySelector("select"));
      }
    }
  });

  document.getElementById("settings").addEventListener("submit", async (event) => {
    event.preventDefault();
    const fd = new FormData(event.target);
    const data = Object.fromEntries(fd);
    for (const key of Object.keys(data)) if (/_s$|_steps$|^num_/.test(key)) data[key] = Number(data[key]);
    data.allowed_models = fd.getAll("allowed_models");
    data.api_key ??= ""; data.aws_region ??= "us-east-1"; data.base_url ??= "http://localhost:11434";
    try {
      await api("/settings", { method: "PUT", body: JSON.stringify(data) });
      document.getElementById("saved").textContent = "Saved.";
      showMode(data.mode);
      document.getElementById("settings-error").textContent = "";
    } catch (error) { document.getElementById("settings-error").textContent = error.message; }
  });
}

function heatCell(value, tip) {
  const strength = Math.round(12 + value * 0.8);
  const ink = strength > 75 ? "#fff" : "var(--ink)";
  return `<td class="cell" data-tip="${esc(tip)}" style="background:color-mix(in srgb, var(--accent) ${strength}%, var(--surface));color:${ink}">${value}</td>`;
}

function fmtPct(v) { return v == null ? "—" : (v * 100).toFixed(0) + "%"; }
function fmtNum(v) { return v == null ? "—" : String(v); }
function fmtF1(v) { return v == null ? "—" : v.toFixed(3); }
function fmtDur(s) { return s == null ? "—" : s < 60 ? s + "s" : Math.round(s / 60) + "m " + Math.round(s % 60) + "s"; }
function fmtDate(iso) { if (!iso) return "—"; const d = new Date(iso); return d.toLocaleDateString() + " " + d.toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"}); }
function modelChip(m) { return m ? `<span class="chip">${esc(m.split(":")[0].split("/").pop())}</span>` : "—"; }
// config_hash stored as system_prompt_hash — last 6 chars shown as version label.
function versionChip(hash) { return hash ? `<span class="chip" style="font-family:monospace;font-size:0.75em;opacity:0.8" title="Config version: system prompt + inference params + provider">v·${esc(hash.slice(-6))}</span>` : ""; }

function metricCell(val, good, bad) {
  const pct = val == null ? null : Math.round(val * 100);
  const color = val == null ? "" : val >= good ? "var(--good)" : val >= bad ? "var(--warn)" : "var(--critical)";
  return `<td class="num" style="color:${color};font-weight:600">${fmtPct(val)}</td>`;
}

async function renderEvals() {
  const data = await api("/evals");
  const gap = data.gap || [], fix = data.fix || [], coding = data.coding || [], recheck = data.recheck || [];

  function gapTable(rows) {
    if (!rows.length) return `<p class="muted">No gap agent runs yet.</p>`;
    return `<div class="table-wrap"><table>
      <thead><tr>
        <th>Date</th><th>Service</th><th>Model</th><th>Version</th>
        <th class="num" title="Ground truth gaps available">GT</th>
        <th class="num" title="Agent findings created">Found</th>
        <th class="num" title="True positives — matched ground truth">TP</th>
        <th class="num" title="False positives — hallucinated">FP</th>
        <th class="num" title="False negatives — missed">FN</th>
        <th class="num">Recall</th><th class="num">Precision</th><th class="num">F1</th>
        <th>Status</th><th>Cost</th><th class="num">Duration</th><th class="num" title="Output tokens per second">t/s</th><th>Trace</th>
      </tr></thead>
      <tbody>${rows.map(r => {
        const hasGT = r.eval_gt_count != null;
        const s = r.result_summary || {};
        const dur = r.duration_s ?? (r.started_at && r.finished_at ? (new Date(r.finished_at) - new Date(r.started_at)) / 1000 : null);
        const tps = (r.completion_tokens && dur) ? (r.completion_tokens / dur).toFixed(1) : "—";
        return `<tr data-run-id="${esc(String(r.id))}" data-service-id="${esc(r.service_id)}" style="cursor:pointer" title="Click to view trace">
          <td>${fmtDate(r.started_at)}</td>
          <td>${esc(r.service_name)}</td>
          <td>${modelChip(r.model)}</td>
          <td>${versionChip(r.system_prompt_hash)}</td>
          <td class="num">${hasGT ? r.eval_gt_count : "<span class='muted'>n/a</span>"}</td>
          <td class="num">${fmtNum(s.findings_created)}</td>
          <td class="num">${hasGT ? fmtNum(r.eval_tp) : "—"}</td>
          <td class="num">${hasGT ? fmtNum(r.eval_fp) : "—"}</td>
          <td class="num">${hasGT ? fmtNum(r.eval_fn) : "—"}</td>
          ${hasGT ? metricCell(r.eval_recall, 0.8, 0.5) : "<td class='num muted'>—</td>"}
          ${hasGT ? metricCell(r.eval_precision, 0.8, 0.5) : "<td class='num muted'>—</td>"}
          <td class="num" style="font-weight:600">${hasGT ? fmtF1(r.eval_f1) : "—"}</td>
          <td>${r.status === "completed" ? '<span class="chip ok">completed</span>' : `<span class="chip bad">${esc(r.status)}</span>`}</td>
          <td class="num">${r.cost_usd ? "$" + r.cost_usd.toFixed(4) : "—"}</td>
          <td class="num">${fmtDur(dur)}</td>
          <td class="num">${tps}</td>
          <td><span class="muted" style="font-size:0.8em">↕ trace</span></td>
        </tr>`;
      }).join("")}</tbody></table></div>
      <p class="muted" style="margin-top:8px">Ground truth covers: identity-service, payments-service, ledger-service, fraud-service (5 planted gaps). Green ≥80 %, amber ≥50 %, red &lt;50 %.</p>`;
  }

  function fixTable(rows) {
    if (!rows.length) return `<p class="muted">No fix agent runs yet.</p>`;
    return `<div class="table-wrap"><table>
      <thead><tr><th>Date</th><th>Service</th><th>Model</th>
        <th class="num">Attempted</th><th class="num">Succeeded</th><th class="num">Success rate</th>
        <th>Duration</th><th>Cost</th><th>Status</th><th>Trace</th>
      </tr></thead>
      <tbody>${rows.map(r => {
        const s = r.result_summary || {};
        const rate = s.attempted ? s.succeeded / s.attempted : null;
        return `<tr data-run-id="${esc(String(r.id))}" data-service-id="${esc(r.service_id)}" style="cursor:pointer" title="Click to view trace">
          <td>${fmtDate(r.started_at)}</td>
          <td>${esc(r.service_name)}</td>
          <td>${modelChip(r.model)}</td>
          <td class="num">${fmtNum(s.attempted)}</td>
          <td class="num">${fmtNum(s.succeeded)}</td>
          ${metricCell(rate, 0.8, 0.5)}
          <td>${fmtDur(r.duration_s)}</td>
          <td class="num">${r.cost_usd ? "$" + r.cost_usd.toFixed(4) : "—"}</td>
          <td>${r.status === "completed" ? '<span class="chip ok">completed</span>' : `<span class="chip bad">${esc(r.status)}</span>`}</td>
          <td><span class="muted" style="font-size:0.8em">↕ trace</span></td>
        </tr>`;
      }).join("")}</tbody></table></div>`;
  }

  function codingTable(rows) {
    if (!rows.length) return `<p class="muted">No coding agent runs yet.</p>`;
    return `<div class="table-wrap"><table>
      <thead><tr><th>Date</th><th>Service</th><th>Model</th>
        <th>Result</th><th>Duration</th><th>Cost</th><th>Status</th><th>Trace</th>
      </tr></thead>
      <tbody>${rows.map(r => {
        const s = r.result_summary || {};
        const badge = s.passed === true ? '<span class="chip ok">passed</span>'
                    : s.passed === false ? '<span class="chip bad">failed</span>'
                    : `<span class="chip">${esc(r.status)}</span>`;
        return `<tr data-run-id="${esc(String(r.id))}" data-service-id="${esc(r.service_id)}" style="cursor:pointer" title="Click to view trace">
          <td>${fmtDate(r.started_at)}</td>
          <td>${esc(r.service_name)}</td>
          <td>${modelChip(r.model)}</td>
          <td>${badge}</td>
          <td>${fmtDur(r.duration_s)}</td>
          <td class="num">${r.cost_usd ? "$" + r.cost_usd.toFixed(4) : "—"}</td>
          <td>${r.status === "passed" ? '<span class="chip ok">passed</span>' : r.status === "failed" ? '<span class="chip bad">failed</span>' : `<span class="chip">${esc(r.status)}</span>`}</td>
          <td><span class="muted" style="font-size:0.8em">↕ trace</span></td>
        </tr>`;
      }).join("")}</tbody></table></div>`;
  }

  // Active tab state
  const activeTab = (location.hash.split("/")[2]) || "gap";
  const tabs = [["gap", "Gap Agent"], ["fix", "Fix Agent"], ["coding", "Coding Agent"], ["recheck", "Recheck"]];
  const tabBar = tabs.map(([k, l]) =>
    `<a href="#/runs/${k}" class="tab${activeTab === k ? " active" : ""}">${l}
      <span class="chip">${(data[k] || []).length}</span></a>`
  ).join("");

  let body = "";
  if (activeTab === "gap") body = gapTable(gap);
  else if (activeTab === "fix") body = fixTable(fix);
  else if (activeTab === "coding") body = codingTable(coding);
  else if (activeTab === "recheck") {
    if (!recheck.length) body = `<p class="muted">No recheck runs yet.</p>`;
    else body = `<div class="table-wrap"><table><thead><tr><th>Date</th><th>Service</th><th>Model</th><th>Duration</th><th>Cost</th><th>Status</th><th>Trace</th></tr></thead>
      <tbody>${recheck.map(r => `<tr data-run-id="${esc(String(r.id))}" data-service-id="${esc(r.service_id)}" style="cursor:pointer" title="Click to view trace">
        <td>${fmtDate(r.started_at)}</td><td>${esc(r.service_name)}</td><td>${modelChip(r.model)}</td>
        <td>${fmtDur(r.duration_s)}</td><td class="num">${r.cost_usd ? "$" + r.cost_usd.toFixed(4) : "—"}</td>
        <td>${r.status === "completed" ? '<span class="chip ok">completed</span>' : `<span class="chip">${esc(r.status)}</span>`}</td>
        <td><span class="muted" style="font-size:0.8em">↕ trace</span></td>
      </tr>`).join("")}</tbody></table></div>
      <p class="muted" style="margin-top:8px">Recheck outcomes are shown in Findings. Click a row to expand the trace.</p>`;
  }

  view.innerHTML = `<div class="page-head"><div>
      <h1>Run history</h1>
      <p class="sub">Every agent run across all services. Gap agent scores include ground truth metrics (precision/recall/F1) so you can compare models side by side.</p>
    </div></div>
    <div class="tab-bar" style="display:flex;gap:4px;margin-bottom:16px;border-bottom:1px solid var(--line);padding-bottom:0">${tabBar}</div>
    <section class="card">${body}</section>`;

  document.querySelectorAll(".tab-bar .tab").forEach(a => {
    a.addEventListener("click", e => { e.preventDefault(); location.hash = a.getAttribute("href").replace("#/evals/", "#/runs/"); route(); });
  });

  view.querySelectorAll("tbody tr[data-run-id]").forEach(tr => {
    tr.addEventListener("click", async () => {
      const next = tr.nextElementSibling;
      if (next && next.classList.contains("trace-expand")) { next.remove(); return; }
      const svc = await api(`/services/${encodeURIComponent(tr.dataset.serviceId)}`);
      const run = svc.agent_runs.find(r => String(r.id) === tr.dataset.runId);
      const expand = document.createElement("tr");
      expand.className = "trace-expand";
      const dur = run?.duration_s ?? (run?.started_at && run?.finished_at ? (new Date(run.finished_at) - new Date(run.started_at)) / 1000 : null);
      const tps = (run?.completion_tokens && dur) ? (run.completion_tokens / dur).toFixed(1) : null;
      const metricsStrip = `<div style="display:flex;gap:20px;flex-wrap:wrap;padding:8px 0 12px;font-size:0.85em;color:var(--muted)">
        ${run?.system_prompt_hash ? `<span title="Config version: system prompt + inference params + provider"><b>version</b> <code style="font-size:0.9em">${esc(run.system_prompt_hash)}</code></span>` : ""}
        ${dur != null ? `<span><b>duration</b> ${fmtDur(dur)}</span>` : ""}
        ${tps ? `<span><b>t/s</b> ${tps}</span>` : ""}
        ${run?.prompt_tokens ? `<span><b>prompt tokens</b> ${run.prompt_tokens.toLocaleString()}</span>` : ""}
        ${run?.completion_tokens ? `<span><b>completion tokens</b> ${run.completion_tokens.toLocaleString()}</span>` : ""}
        ${run?.cost_usd ? `<span><b>cost</b> $${run.cost_usd.toFixed(4)}</span>` : ""}
      </div>`;
      expand.innerHTML = `<td colspan="20" style="padding:0 16px 12px;background:var(--surface)"><div style="border-left:3px solid var(--accent);padding-left:12px">
        ${metricsStrip}
        ${run?.trace?.length ? traceList(run.trace) : "<p class='muted' style='padding:8px 0'>No trace recorded.</p>"}
      </div></td>`;
      tr.after(expand);
    });
  });
}

async function renderPlatform() {
  const o = await api("/overview");
  const top = [...o.recurring].sort((a, b) => b.open_findings - a.open_findings);
  view.innerHTML = `<div class="page-head"><div><h1>Platform insights</h1>
      <p class="sub">Aggregate view for the AI coding-agent platform team. Use it to find blockers worth solving once, across teams.</p></div></div>
    <section class="card" style="margin-bottom:16px"><h2>Recurring blockers</h2><p class="muted">Sorted by open findings across every registered service, including optional test data.</p>
      <div class="table-wrap"><table><thead><tr><th>Dimension</th><th class="num">Open findings</th><th class="num">Services affected</th></tr></thead>
      <tbody>${top.map((r) => `<tr><td>${esc(r.label)}</td><td class="num">${r.open_findings}</td><td class="num">${r.services_affected}</td></tr>`).join("")}</tbody></table></div></section>
    <section class="card"><h2>Readiness heatmap</h2><p class="muted">Static check score per dimension, 0 to 100. Stronger blue is higher.</p>
      <div class="table-wrap"><table class="heat"><thead><tr><th>Service</th>${dimensions.map((d) => `<th>${esc(d.label.split(" ")[0])}</th>`).join("")}</tr></thead>
      <tbody>${o.services.filter((s) => s.score !== null).map((s) => `<tr><td>${esc(s.name)}</td>${dimensions.map((d) => heatCell(s.dimensions[d.key], `${s.name}, ${d.label}: ${s.dimensions[d.key]}`)).join("")}</tr>`).join("")}</tbody></table></div></section>`;
}

async function renderRegistry() {
  const rows = await api("/model-registry");
  const fmt = (v, digits = 2) => v != null ? v.toFixed(digits) : "—";
  const pct = (v) => v != null ? (v * 100).toFixed(1) + "%" : "—";
  const ms  = (v) => v != null ? Math.round(v) + " ms" : "—";
  const dur = (v) => v != null ? v.toFixed(1) + " s" : "—";

  const agentTypes = ["gap", "fix", "coding", "recheck"];
  const byType = Object.fromEntries(agentTypes.map(t => [t, rows.filter(r => r.agent_type === t)]));

  function agentSection(type, typeRows) {
    if (!typeRows.length) return "";
    const hasEval = typeRows.some(r => r.avg_precision != null || r.avg_recall != null);
    const hasHall = typeRows.some(r => r.avg_hallucination_rate != null);
    return `<section class="card" style="margin-bottom:16px">
      <h2 style="text-transform:capitalize">${type} agent</h2>
      <div class="table-wrap"><table>
        <thead><tr>
          <th>Model</th>
          <th>Prompt</th>
          <th class="num">Runs</th>
          <th class="num">Fail %</th>
          ${hasEval ? `<th class="num">Precision</th><th class="num">Recall</th><th class="num">F1</th>` : ""}
          ${hasHall ? `<th class="num">Hallucination</th>` : ""}
          <th class="num">Avg cost</th>
          <th class="num">Avg steps</th>
          <th class="num">Avg duration</th>
          <th class="num">P50 latency</th>
          <th class="num">P95 latency</th>
        </tr></thead>
        <tbody>${typeRows.map(r => {
          const failRate = r.run_count ? (r.failure_count / r.run_count * 100).toFixed(1) + "%" : "—";
          const model = r.model.includes("/") ? r.model.split("/").pop() : r.model;
          return `<tr>
            <td title="${esc(r.model)}">${esc(model)}</td>
            <td><code style="font-size:11px">${esc(r.prompt_hash)}</code></td>
            <td class="num">${r.run_count}</td>
            <td class="num">${failRate}</td>
            ${hasEval ? `<td class="num">${pct(r.avg_precision)}</td><td class="num">${pct(r.avg_recall)}</td><td class="num">${pct(r.avg_f1)}</td>` : ""}
            ${hasHall ? `<td class="num">${pct(r.avg_hallucination_rate)}</td>` : ""}
            <td class="num">${r.avg_cost_usd != null ? "$" + r.avg_cost_usd.toFixed(4) : "—"}</td>
            <td class="num">${fmt(r.avg_steps, 1)}</td>
            <td class="num">${dur(r.avg_duration_s)}</td>
            <td class="num">${ms(r.p50_latency_ms)}</td>
            <td class="num">${ms(r.p95_latency_ms)}</td>
          </tr>`;
        }).join("")}</tbody>
      </table></div>
    </section>`;
  }

  view.innerHTML = `
    <h1>Model Registry</h1>
    <p class="muted" style="margin-bottom:20px">Aggregated performance per model × agent type × prompt version. Updated after every run.</p>
    ${rows.length === 0
      ? `<section class="card"><p class="muted">No runs recorded yet. Run an agent to populate the registry.</p></section>`
      : agentTypes.map(t => agentSection(t, byType[t])).join("")}`;
}

async function route() {
  clearTimeout(poll);
  const page = location.hash.replace(/^#\/?/, "").split("/")[0] || "readiness";
  document.querySelectorAll("[data-nav]").forEach((link) => {
    if (link.dataset.nav === page) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
  });
  tooltip.hidden = true;
  const pages = { readiness: renderReadiness, findings: renderFindings, coding: renderCoding, runs: renderEvals, evals: renderEvals, registry: renderRegistry, platform: renderPlatform, settings: renderSettings };
  try {
    await (pages[page] ?? renderReadiness)();
  } catch (error) {
    view.innerHTML = `<p class="error" role="alert">${esc(error.message)}</p>`;
  }
}

function showMode(mode) {
  document.getElementById("mode-banner").hidden = mode !== "simulated";
}

async function loadServices() {
  services = await api("/services");
  select.innerHTML = services.map((s) => `<option value="${esc(s.id)}" ${s.id === current ? "selected" : ""}>${esc(s.name)}${s.id === PRIMARY ? "" : " (test data)"}</option>`).join("");
}

document.addEventListener("mousemove", (event) => {
  const target = event.target.closest?.("[data-tip]");
  tooltip.hidden = !target;
  if (target) {
    tooltip.textContent = target.dataset.tip;
    tooltip.style.left = `${Math.min(event.clientX + 12, innerWidth - 270)}px`;
    tooltip.style.top = `${event.clientY + 14}px`;
  }
});
select.addEventListener("change", () => { current = select.value; route(); });
addEventListener("hashchange", route);

const registerDialog = document.getElementById("register-dialog");
document.getElementById("register-btn").addEventListener("click", () => {
  document.getElementById("register-error").textContent = "";
  document.getElementById("register-form").reset();
  registerDialog.showModal();
});
document.getElementById("register-cancel").addEventListener("click", () => registerDialog.close());
document.getElementById("register-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const errEl = document.getElementById("register-error");
  errEl.textContent = "";
  try {
    const svc = await api("/services", { method: "POST", body: JSON.stringify(Object.fromEntries(fd)) });
    registerDialog.close();
    await loadServices();
    current = svc.id;
    select.value = current;
    location.hash = "#/";
    route();
  } catch (err) { errEl.textContent = err.message; }
});

Promise.all([api("/dimensions"), loadServices(), api("/llm")]).then(([rows, , status]) => {
  dimensions = rows;
  showMode(status.settings.mode);
  route();
});
