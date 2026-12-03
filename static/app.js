const view = document.getElementById("view");
const tooltip = document.getElementById("tooltip");
const select = document.getElementById("service-select");
const PRIMARY = "notifications-service";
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
  const last = run.trace.at(-1);
  return `<div class="card running" role="status"><i class="spinner"></i><div><strong>${esc(run.title)}</strong>
    <div class="muted">${run.model === "Simulated" ? "Simulated run with prepared data." : `Running on ${esc(run.model)}.`} ${last ? `Step ${last.step}: ${esc(last.tool ?? "thinking")}` : "Loading the model."}</div></div></div>`;
}

function watch(run, refresh) {
  clearTimeout(poll);
  if (run?.status === "running") poll = setTimeout(refresh, 1500);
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
  const open = s.findings.filter((f) => f.status !== "verified");
  const groups = dimensions.map((d) => ({ ...d, rows: s.checks.filter((c) => c.dimension === d.key) }));
  view.innerHTML = `
    <div class="page-head"><div><div class="eyebrow">Service readiness</div><h1>${esc(s.name)}</h1>
      <p class="sub">Is this service ready for AI coding agents before stories are assigned to them?</p></div>
      <div class="page-actions">
        ${assessed ? `<button class="ghost" id="reassess" ${active ? "disabled" : ""}>Reassess</button>
          ${!active && !s.agent_runs.some((r) => r.kind === "gap") ? `<button class="ghost" id="run-gap" ${active ? "disabled" : ""}>Run Gap Agent</button>` : ""}
          <a href="#/findings"><button class="ghost" tabindex="-1">Review Findings</button></a>
          <a href="#/coding"><button tabindex="-1">Validate with Coding Agent</button></a>`
        : `<button id="assess" ${active ? "disabled" : ""}>Assess Readiness</button>`}
      </div></div>
    <div class="error" id="action-error" role="alert"></div>
    ${runningBanner(active)}
    <section class="card" style="margin-bottom:16px"><dl class="facts">
      <div><dt>Owner</dt><dd>${esc(s.team)}</dd></div>
      <div><dt>Repository</dt><dd>${s.kind === "sample" ? `samples/repos/${esc(s.id)}` : esc(s.path)}</dd></div>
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
      <div class="card" style="grid-column:1/-1"><div class="muted">Coding task</div>${codingSummary(coding)}</div>
    </section>
    <section class="card"><h2>Readiness criteria</h2>
      ${groups.filter((g) => g.rows.length).map((g) => {
        const dimPassing = g.rows.filter((c) => c.passed).length;
        const dimTotal = g.rows.length;
        return `<div class="check-group"><h3>${esc(g.label)} <span class="muted" style="font-size:0.8em;font-weight:400">${dimPassing}/${dimTotal}</span></h3>
        ${g.rows.map((c) => `<div class="check-row"><span class="check-mark ${c.passed ? "ok" : "no"}">${c.passed ? "✓" : "✕"}</span>
          <div>${esc(c.title)}<div class="muted">${esc(c.evidence[0]?.detail ?? "")}</div></div></div>`).join("")}</div>`;
      }).join("")}
    </section>
    ${(() => {
      const runs = s.agent_runs.filter((r) => ["gap", "fix", "recheck"].includes(r.kind));
      if (!runs.length) return "";
      const kindLabel = { gap: "Gap Analysis", fix: "Fix", recheck: "Recheck" };
      const rows = runs.slice(0, 6).map((r) => {
        const dur = r.started_at && r.finished_at ? Math.round((new Date(r.finished_at) - new Date(r.started_at)) / 1000) : null;
        const steps = r.trace?.length ?? 0;
        const cost = r.cost_usd ? `$${r.cost_usd.toFixed(4)}` : "—";
        const statusDot = r.status === "done" || r.status === "passed" ? "good" : r.status === "running" ? "none" : r.status === "error" || r.status === "failed" ? "bad" : "none";
        const traceCell = r.trace_url
          ? `<a href="${esc(r.trace_url)}" target="_blank" rel="noopener" style="font-size:0.8em;white-space:nowrap">View ↗</a>`
          : `<span style="color:var(--ink-3);font-size:0.8em">—</span>`;
        return `<tr>
          <td>${esc(kindLabel[r.kind] || r.kind)}</td>
          <td style="font-size:0.85em">${esc(r.model || "—")}</td>
          <td><span class="status"><i class="dot ${statusDot}"></i>${esc(r.status)}</span></td>
          <td class="num">${steps}</td>
          <td class="num">${dur !== null ? `${dur}s` : "—"}</td>
          <td class="num">${cost}</td>
          <td>${traceCell}</td>
        </tr>`;
      }).join("");
      return `<section class="card" style="margin-top:16px"><h2>Agent runs</h2>
        <div class="table-wrap"><table><thead><tr><th>Agent</th><th>Model</th><th>Status</th><th class="num">Steps</th><th class="num">Duration</th><th class="num">Est. cost</th><th>Trace</th></tr></thead>
        <tbody>${rows}</tbody></table></div></section>`;
    })()}` : `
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
  watch(active, renderReadiness);
}

async function renderFindings() {
  const s = await api(`/services/${encodeURIComponent(current)}`);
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
      <p class="sub">${open.length} open — <strong>${agentCount} from Agent</strong>${jiraCount ? ` (${jiraCount} Jira ticket${jiraCount !== 1 ? "s" : ""})` : ""}, <strong>${scriptCount} from scripts</strong> · ${closed.length} closed</p></div>
      <div class="page-actions">
        ${hasOpenAgent && !active ? `<button class="ghost" id="run-fix">Run Fix Agent</button>` : ""}
        <a href="#/"><button tabindex="-1">Reassess</button></a>
      </div></div>
    ${runningBanner(active)}
    ${dimGroups.map(dimSection).join("")}
    ${uncatFindings.length ? `<section class="card" style="margin-bottom:16px"><h2>Uncategorised</h2>${uncatFindings.map((f) => findingCard(f, s.fixes)).join("")}</section>` : ""}
    ${!open.length ? `<section class="card"><p class="muted">No open findings.</p></section>` : ""}
    ${closed.length ? `<section class="card"><h2>Closed (${closed.length})</h2><p class="muted">Proved by reassessment.</p>
      ${closed.map((f) => `<div class="check-row"><span class="check-mark ok">✓</span><div>${esc(f.title)}<div class="muted">${esc(dimLabel(f.dimension))} · ${f.source !== "script" ? "Agent" : "Script"}${f.jira_key ? ` · ${esc(f.jira_key)}` : ""}</div></div></div>`).join("")}</section>` : ""}`;
  document.getElementById("run-fix")?.addEventListener("click", async () => {
    try { await startAgent("fix"); renderFindings(); } catch (error) { showError(error); }
  });
  bindFixes(renderFindings);
  watch(active, renderFindings);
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
    ${runningBanner(active)}
    ${task ? `<section class="split">
      <div class="card"><div class="muted">Task</div><h2>${esc(task.id)}: ${esc(task.title)}</h2><p style="margin-top:6px">${esc(task.description)}</p></div>
      <div class="card"><div class="muted">Outcome</div>${codingSummary(run)}</div>
    </section>` : ""}
    ${run ? resultCards(run) : ""}
    ${!simulated && diagnosis && diagnosis.status !== "running" ? `<section class="card" style="margin-bottom:16px"><h2>Diagnosis</h2>
      <p class="muted">Routed to ${diagnosis.result.route === "script" ? "a known-pattern script" : `the Gap Analysis Agent (${esc(diagnosis.model)})`}.</p>
      ${(diagnosis.result.outcomes ?? []).map((o) => `<div class="check-row"><span></span><div>${o.action === "updated" ? "Added evidence to" : "Opened"} a finding: <a href="#/findings">${esc(o.title)}</a></div></div>`).join("") || `<p>No repository cause found. This looks like the model's own mistake.</p>`}
    </section>` : ""}
    ${run?.trace.length ? `<section class="card"><h2>Execution trace</h2>${traceList(run.trace)}</section>` : ""}`;
  const launch = (id, kind, source) => document.getElementById(id)?.addEventListener("click", async () => {
    try { await startAgent(kind, source); renderCoding(); } catch (error) { showError(error); }
  });
  launch("validate", "coding");
  launch("diagnose", "diagnose", run?.id);
  watch(active, renderCoding);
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
    const models = allProviders[providerKey] || [];
    if (!models.length) return `<p class="muted">No models for this provider.</p>`;
    const ca = new Set(currentAllowed);
    return `<div class="wide" style="display:flex;flex-direction:column;gap:6px;margin-top:4px">
      <p class="muted" style="margin:0">Router auto-selects the best model per task. Enable all you want available.</p>
      ${models.map((m) => `<div style="display:flex;align-items:center;gap:10px">
        <input type="checkbox" name="allowed_models" value="${esc(m.name)}" ${!ca.size || ca.has(m.name) ? "checked" : ""} style="cursor:pointer;width:16px;height:16px;flex-shrink:0">
        <span style="flex:1;font-size:13px">${esc(m.label || m.name)}</span>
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
        <span class="muted" style="font-size:0.85em">API key read from macOS Keychain automatically.</span>
        <div style="margin-top:4px">
          <span style="font-size:0.85em">NVIDIA${keychainBadge("nvidia")}</span>
          &nbsp;&nbsp;
          <span style="font-size:0.85em">Groq${keychainBadge("groq")}</span>
        </div>
        <p class="muted" style="font-size:0.8em;margin-top:6px">To add or update: <code>security add-generic-password -a "groq" -s "agentready-groq" -w "KEY"</code></p>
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

  view.innerHTML = `<div class="page-head"><div><h1>Settings</h1>
      <p class="sub">Pick your LLM provider, enable the models you want available, and the router picks the best one per task automatically.</p></div></div>
    <section class="card" style="margin-bottom:16px"><h2>Connection</h2>
      <p id="conn-status">${connStatus}</p>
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
      <p class="muted" style="font-size:0.9em;margin-bottom:8px">LangSmith traces every agent run — tool calls, LLM inputs/outputs, token usage. Each run shows a "View ↗" link on the Readiness page.</p>
      <div style="margin-bottom:6px">
        <span style="font-size:0.9em">LangSmith</span>
        ${hasLangsmith
          ? `<span style="font-size:0.8em;color:var(--green,#2a9d5c);margin-left:6px">● key in Keychain</span>`
          : `<span style="font-size:0.8em;color:var(--ink-2);margin-left:6px">○ not in Keychain</span>`}
      </div>
      <p class="muted" style="font-size:0.8em;margin-top:4px">To add: <code>security add-generic-password -a "langsmith" -s "agentready-langsmith" -w "KEY"</code></p>
      <p class="muted" style="font-size:0.8em">Get your API key at <code>smith.langchain.com → Settings → API Keys</code></p>
    </section>`;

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

async function route() {
  clearTimeout(poll);
  const page = location.hash.replace(/^#\/?/, "").split("/")[0] || "readiness";
  document.querySelectorAll("[data-nav]").forEach((link) => {
    if (link.dataset.nav === page) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
  });
  tooltip.hidden = true;
  const pages = { readiness: renderReadiness, findings: renderFindings, coding: renderCoding, platform: renderPlatform, settings: renderSettings };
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
document.getElementById("reset").addEventListener("click", async () => {
  if (!confirm("Reset the demo to its baseline? Registered services and history will be removed.")) return;
  await api("/demo/reset", { method: "POST" });
  current = PRIMARY;
  await loadServices();
  location.hash = "#/";
  route();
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
    // assess (script checks) first, then gap agent — gap requires checks to exist
    try {
      await api(`/services/${encodeURIComponent(svc.id)}/assess`, { method: "POST" });
      route();
      await startAgent("gap");
      route();
    } catch (_) { /* non-fatal — user can run manually */ }
  } catch (err) { errEl.textContent = err.message; }
});

Promise.all([api("/dimensions"), loadServices(), api("/llm")]).then(([rows, , status]) => {
  dimensions = rows;
  showMode(status.settings.mode);
  route();
});
