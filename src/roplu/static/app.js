// Local, read-only console. All server strings become text nodes.
import { dataTable, copyValue, preferences, tooltips } from "./odd.js";
const byId = id => document.getElementById(id);
const detail = byId("detail");
const search = byId("search");
const filter = byId("filter");
let interval = 10000;
let timer;
let snapshot;
let paused = false;
let updating = false;
let inspection = 0;

function element(tag, ...children) {
  const node = document.createElement(tag);
  for (const child of children) node.append(child ?? "—");
  return node;
}

function styled(tag, className, ...children) {
  const node = element(tag, ...children);
  node.className = className;
  return node;
}

function link(label, path) {
  const node = styled("a", "link", label);
  node.href = path;
  return node;
}

function action(label, run) {
  const node = styled("button", "odd-button odd-quiet link", label);
  node.type = "button";
  node.addEventListener("click", run);
  return node;
}

function badge(state) {
  if (!state) return "Pending";
  const node = styled("span", "badge", state);
  node.dataset.state = state;
  return node;
}

function timestamp(value, reference) {
  if (!value) return "—";
  const date = new Date(value);
  let text = date.toLocaleString();
  if (reference) {
    const seconds = Math.floor((Date.parse(reference) - date) / 1000);
    const units = [[86400, "d"], [3600, "h"], [60, "m"], [1, "s"]];
    const unit = units.find(([size]) => seconds >= size);
    if (unit) text = Math.floor(seconds / unit[0]) + unit[1] + " ago";
    else if (seconds === 0) text = "Just now";
  }
  const node = element("time", text);
  node.dateTime = value;
  node.title = value;
  return node;
}

function facts(fields) {
  const list = element("dl");
  for (const [key, value] of Object.entries(fields)) {
    list.append(element("dt", key), element("dd", value));
  }
  return list;
}

// Preserve sort and page across polling, and keep every local table independent.
const tables = new Map();
function table(headers, rows, empty, key = headers.join(" / ")) {
  const columns = headers.map(name => {
    if (["Last report", "Last heartbeat", "Last seen", "Submitted", "Created", "Time", "Updated", "Registered"].includes(name)) {
      return { value: cell => {
        const time = cell?.localName === "time" ? cell : cell?.querySelector?.("time");
        return time ? Date.parse(time.dateTime) : null;
      } };
    }
    if (name === "Controller command") return { sortable: false };
    if (["Task", "Platform", "Peer", "Attempt", "Status", "State", "Outcome"].includes(name)) {
      return { value: cell => cell?.firstChild?.textContent ?? cell };
    }
    return {};
  });
  function draw() {
    const node = dataTable({
      headers, columns, rows, empty, label: key, state: tables.get(key),
      onChange(state, focusKey) {
        tables.set(key, state);
        const next = draw();
        node.replaceWith(next);
        const target = next.querySelector('[data-table-focus="' + focusKey + '"]');
        target?.focus({ preventScroll: true });
        target?.scrollIntoView({ block: "nearest", inline: "nearest" });
      }
    });
    return node;
  }
  return draw();
}

function firstPage(...prefixes) {
  for (const [key, state] of tables) {
    if (prefixes.some(prefix => key.startsWith(prefix))) state.page = 1;
  }
}

function attemptButton(id, label = id.slice(0, 8)) {
  const button = action(label, () => inspect(id));
  button.title = id;
  button.setAttribute("aria-label", "Inspect " + label + " · " + id);
  return button;
}

function task(attempt) {
  return element("div", attemptButton(attempt.id, attempt.task_id),
    element("small", attempt.id.slice(0, 8) + (attempt.phase === "HOLD" ? " · " + attempt.reason : "")));
}

function outcome(a) {
  const result = element("div", badge(a.outcome));
  if (a.exit_code != null) result.append(element("small", "Exit " + a.exit_code));
  if (a.cancel_requested && !a.outcome) result.append(element("small", "Cancellation requested"));
  return result;
}

function attempts(rows, now, empty = "No attempts recorded yet.", key = "Recent attempts") {
  return table(["Task", "Worker", "Resource", "Phase", "Outcome", "Created"],
    rows.map(a => [task(a), a.worker_id, a.resource_id, badge(a.phase),
      outcome(a), timestamp(a.created_at, now)]), empty, key);
}

function historyView(data) {
  const query = search.value.trim().toLowerCase();
  const rows = data.attempts.filter(a => {
    const matches = filter.value === "ALL" ||
      (filter.value === "ACTIVE" && a.phase !== "RELEASED") ||
      filter.value === a.phase || filter.value === a.outcome;
    return matches && [a.id, a.task_id, a.worker_id, a.resource_id, a.phase,
      a.outcome, a.reason].some(value => value?.toLowerCase().includes(query));
  });
  const empty = data.attempts.length ? "No matches. Clear the search or change the filter."
    : "No attempts recorded yet.";
  return [
    attempts(rows, data.generated_at, empty, "Attempt history"),
    element("small", rows.length + " matched · " + data.counts.attempts +
      " recorded locally · Search covers the latest 100 and all unreleased attempts.")
  ];
}

function stat(label, value, caption) {
  return styled("div", "stat", styled("span", "label", label),
    element("strong", value), element("small", caption));
}

// Admission is the server's count. Worker observations explain the snapshot
// without projecting a fresh decision onto an individual free slot.
function availability({ drain, counts, capacity }) {
  const blocked = capacity.free - counts.eligible;
  if (drain) return ["Local drain is on", "New work is paused, even when slots are free."];
  if (!capacity.total) return ["No slots registered", "Review the local worker and resource inventory."];
  if (!capacity.free) return ["All slots are reserved", "Leased slots and holds both count as reservations."];
  if (blocked > 0) {
    const title = blocked === 1 ? "1 free slot is ineligible" : blocked + " free slots are ineligible";
    return [title, "Free means unreserved. Admission also depends on worker health, drain and profile."];
  }
  return null;
}

function evidence({ workers, resources, generated_at: now, ttl_s }) {
  const owners = new Set(resources.filter(r => r.state === "FREE").map(r => r.worker_id));
  const observed = workers.filter(w => owners.has(w.id));
  const stale = observed.filter(w => w.effective_health === "STALE");
  if (stale.length === 1) {
    const worker = stale[0];
    return element("p", element("strong", worker.id), " last reported ",
      timestamp(worker.heartbeat_at, now), ", outside the " + ttl_s + "-second window. Current health is unknown.");
  }
  if (stale.length) {
    return element("p", stale.length + " workers with free slots have heartbeats older than " +
      ttl_s + " s. Their current health is unknown.");
  }
  if (observed.some(w => w.draining)) return element("p", "Worker drain is on for at least one free slot.");
  if (observed.some(w => w.effective_health === "UNKNOWN")) {
    return element("p", "A worker with a free slot has no confirmed health report.");
  }
  if (observed.some(w => w.effective_health === "UNHEALTHY")) {
    return element("p", "A worker with a free slot reported unhealthy.");
  }
  return null;
}

function slots({ resources, capacity }) {
  if (!resources.length) return [];
  const groups = resources.length > 8
    ? [["FREE", capacity.free], ["LEASED", capacity.leased], ["HOLD", capacity.held]]
        .filter(([, count]) => count).map(([state, count]) => ({ state, id: String(count) }))
    : resources;
  return groups.map(({ id, state, worker_id }) => {
    const slot = styled("div", "slot", element("span", [id, worker_id].filter(Boolean).join(" · ")), badge(state));
    slot.dataset.state = state;
    return slot;
  });
}

// Surface only observations from this controller. Quota and worker slots have
// different units, and the list of known platforms includes unconnected ones.
const fleetModes = {
  platforms: ["verified", "observed", "unavailable", "stale", "unconnected"],
  peers: ["OK", "STALE", "DRAINED", "REVOKED", "UNKNOWN"],
  jobs: ["UNRESOLVED", "RELEASED", "NOT_STARTED"]
};
const inventoryFailures = {
  "access": "Access unavailable",
  "missing-client": "Missing client",
  "not-configured": "Not configured",
  "service": "Service unavailable",
  "error": "Collection error"
};
let fleetMode = "platforms";

function matches(query, ...values) {
  return !query || values.some(value => value != null &&
    String(value).toLowerCase().includes(query));
}

function queryFor(view) {
  return byId(view + "-search").value.trim().toLowerCase();
}

function label(value) {
  return value === "OK" ? value : value[0].toUpperCase() +
    value.slice(1).toLowerCase().replaceAll("_", " ");
}

function options(id, first, values, format = label) {
  const input = byId(id);
  const selected = input.value;
  const list = ["", ...new Set(values)];
  if (list.length === input.options.length &&
    list.every((value, i) => input.options[i].value === value)) return;
  input.replaceChildren(...list.map(value => new Option(value ? format(value) : first, value)));
  input.value = list.includes(selected) ? selected : "";
}

function named(title, subtitle) {
  return element("div", title, ...(subtitle ? [element("small", subtitle)] : []));
}

function jobState(job) {
  return ["RELEASED", "NOT_STARTED"].includes(job.phase) ? job.phase : "UNRESOLVED";
}

function peerJobs(data, query, status) {
  const jobs = data.dispatches ?? [];
  const peer = byId("peer-filter").value;
  const rows = jobs.filter(j =>
    (!peer || j.peer === peer) && (!status || jobState(j) === status) &&
    matches(query, j.id, j.peer, j.task, j.phase, j.outcome, j.revision, label(j.phase))
  ).sort((a, b) => Number(jobState(b) === "UNRESOLVED") - Number(jobState(a) === "UNRESOLVED"));
  const empty = jobs.length ? "No matches. Clear filters to see all listed jobs."
    : data.dispatches ? "No peer jobs recorded here." : "Peer job history is unavailable.";
  const list = table(["Task", "Peer", "State", "Submitted", "Controller command"],
    rows.map(j => {
      const open = jobState(j) === "UNRESOLVED";
      const step = open ? "recover " + j.peer + " " : "receipt ";
      const state = styled("div", "job-state", badge(j.phase));
      if (j.outcome) state.append(badge(j.outcome));
      const revision = j.revision ? element("abbr", j.revision.slice(0, 15) + "…") : null;
      if (revision) revision.title = j.revision;
      return [named(j.task, revision), j.peer, state, timestamp(j.created_at, data.generated_at),
        command("roplu peer " + step + j.id)];
    }), empty);
  byId("fleet-list").replaceChildren(list);
  byId("fleet-count").textContent = rows.length + " of " + jobs.length + " listed jobs";
  byId("fleet-note").textContent = "Unresolved jobs appear first. Search covers all unresolved jobs and the latest 100 closed jobs.";
}

function pendingCount(peer) {
  if (!peer.pending) return peer.pending;
  const button = action(String(peer.pending), () => {
    byId("show-jobs").click();
    byId("peer-filter").value = peer.id;
    byId("fleet-filter").value = "UNRESOLVED";
    fleetView(snapshot);
    byId("fleet-search").focus();
  });
  button.setAttribute("aria-label", "Review " + peer.pending + " pending for " + peer.id);
  return button;
}

function fleetView(data) {
  const platforms = data.platforms ?? [];
  const peers = data.peers ?? [];
  const isPeer = fleetMode === "peers";
  const isJob = fleetMode === "jobs";
  const entries = isPeer ? peers : platforms;
  const names = new Map(platforms.map(p => [p.id, p.label]));
  const order = fleetModes[fleetMode];
  const state = item => isPeer ? item.health : item.status;
  const count = status => platforms.filter(p => p.status === status).length;
  byId("fleet-stats").replaceChildren(
    stat("Platforms", platforms.length, "Known to this controller"),
    stat("Verified", count("verified"), "With a current peer"),
    stat("Unavailable", count("unavailable"), "Stale reports · " + count("stale")),
    stat("Peers", peers.length, peers.filter(p => p.health === "OK").length + " OK · " +
      peers.reduce((n, p) => n + p.pending, 0) + " pending")
  );
  byId("kind-label").hidden = isPeer || isJob;
  byId("peer-label").hidden = byId("job-note").hidden = !isJob;
  byId("fleet-search-label").textContent = isJob ? "Search jobs" : "Search inventory";
  byId("fleet-search").placeholder = isJob ? "Task, peer, ID or revision" : "Name, ID or source";
  options("fleet-filter", "All statuses", order);
  options("kind-filter", "All types", platforms.map(p => p.kind).sort());
  if (isJob) options("peer-filter", "All peers",
    [...peers.map(p => p.id), ...(data.dispatches ?? []).map(j => j.peer)].sort(), value => value);
  const query = queryFor("fleet");
  const status = byId("fleet-filter").value;
  if (isJob) return peerJobs(data, query, status);
  const kind = byId("kind-filter").value;
  const rows = entries.filter(item =>
    (!status || state(item) === status) && (isPeer || !kind || item.kind === kind) &&
    matches(query, item.id, item.label, item.kind, item.source, item.platform,
      names.get(item.platform), state(item), item.reason, inventoryFailures[item.reason])
  ).sort((a, b) => order.indexOf(state(a)) - order.indexOf(state(b)) ||
    (a.label || a.id).localeCompare(b.label || b.id));
  const empty = entries.length ? "No matches. Clear filters to see the full inventory."
    : isPeer ? "No peers have reported to this controller." : "No platform inventory was supplied.";
  const list = isPeer
    ? table(["Peer", "Platform", "Health", "Last seen", "Eligible", "Attempts", "Pending"],
        rows.map(p => [p.id, names.get(p.platform) || p.platform, badge(p.health),
          timestamp(p.last_seen, data.generated_at), p.eligible, p.attempts, pendingCount(p)]), empty)
    : table(["Platform", "Type", "Status", "Last report", "Resources", "Eligible", "Quota free"],
        rows.map(p => {
          const reported = !["unconnected", "unavailable"].includes(p.status);
          const status = named(badge(p.status.toUpperCase()), inventoryFailures[p.reason] || p.reason);
          if (p.reason) status.title = p.reason;
          return [named(p.label, p.label !== p.id ? p.id : ""), label(p.kind),
            status, named(timestamp(p.observed_at, data.generated_at), p.source),
            reported ? p.resources : null, reported ? p.eligible : null, reported ? p.quota_free : null];
        }), empty);
  byId("fleet-count").textContent = rows.length + " of " + entries.length + " " + fleetMode;
  byId("fleet-list").replaceChildren(list);
  byId("fleet-note").textContent = isPeer
    ? "Peer counts come from separate hosts. A peer may be unavailable even when it last reported free slots."
    : "A dash means no figure was reported. Quotas use each platform’s own units. A report alone does not authorize execution.";
}

// One page is a bounded sequence window. A null end follows the latest status.
// A pinned older window stays in place when new attempts arrive.
let auditThrough = null;
let auditPage;
let auditRequest = 0;

function auditView(_snapshot, page = auditPage) {
  if (!page) return;
  const { events, after, through } = page;
  const query = queryFor("audit");
  const kind = byId("audit-filter").value;
  const tasks = new Map(snapshot.attempts.map(a => [a.id, a.task_id]));
  const filtered = events.filter(e => (!kind || e.kind === kind) &&
    matches(query, e.attempt_id, tasks.get(e.attempt_id), e.kind, e.seq,
      e.detail?.outcome, e.detail?.from));
  const rows = filtered.map(e => {
    const detail = e.detail ?? {};
    const notes = [detail.from && "From " + label(detail.from),
      detail.outcome && label(detail.outcome), detail.exit_code != null && "Exit " + detail.exit_code,
      detail.cancel_requested && "Cancellation requested"].filter(Boolean);
    const taskName = tasks.get(e.attempt_id);
    return [e.seq, badge(e.kind), named(attemptButton(e.attempt_id, taskName),
      taskName ? e.attempt_id.slice(0, 8) : ""), notes.join(" · ") || "—", timestamp(e.at)];
  });
  const range = events.length ? " · #" + events.at(-1).seq + "–" + events[0].seq : "";
  byId("audit-count").textContent = filtered.length + " of " + events.length + " events" + range;
  byId("older").disabled = after === 0;
  byId("newer").disabled = through >= (snapshot.last_event_seq ?? through);
  byId("audit-list").replaceChildren(table(["Seq", "Event", "Attempt", "Details", "Time"], rows,
    events.length ? "No matches on this page. Adjust filters or change pages." : "No events recorded here."));
}

async function loadAudit(end = auditThrough, automatic = false) {
  if (!snapshot || byId("audit").hidden) return;
  const target = byId("audit-list");
  if (automatic && (target.hasAttribute("aria-busy") || deferPolling())) return;
  const request = ++auditRequest;
  const error = byId("audit-error");
  const through = end ?? snapshot.last_event_seq ?? 100;
  const after = Math.max(0, through - 100);
  target.setAttribute("aria-busy", "true");
  if (!auditPage) byId("audit-count").textContent = "Reading events…";
  try {
    if (!Number.isSafeInteger(through) || through < 0) throw new Error("Invalid sequence");
    const data = await read("/api/v1/events?after=" + after);
    if (request !== auditRequest || byId("audit").hidden || detail.open ||
        (automatic && deferPolling()) || target.contains(document.activeElement)) return;
    if (!Array.isArray(data.events) || data.events.some(e => !Number.isSafeInteger(e.seq) ||
        e.seq <= after || !/^[0-9a-f]{32}$/.test(e.attempt_id))) throw new Error("Invalid page");
    const next = { after, through, events: data.events.filter(e => e.seq <= through).reverse() };
    if (end !== auditThrough) firstPage("Seq / Event / Attempt");
    auditView(snapshot, next);
    auditPage = next;
    auditThrough = end;
    error.hidden = true;
  } catch {
    if (request !== auditRequest) return;
    error.textContent = auditPage
      ? "Could not load events. The previous page is still visible. Try the page again."
      : "Could not load events. Choose Refresh to retry.";
    if (!auditPage) byId("audit-count").textContent = "Events unavailable";
    error.hidden = false;
  } finally {
    if (request === auditRequest) target.removeAttribute("aria-busy");
  }
}

function nextCheck(a, action) {
  if (a.phase === "HOLD") {
    if (action === "review") return "No dispatch recorded. Review the reservation before withdrawing it.";
    if (a.terminal) return "A receipt exists. Check the artifact and confirm removal on the original engine.";
    if (!a.container_id) return "Check the original engine for this attempt. A missing reply cannot prove it never started.";
    return "Inspect the original container and check for an exit receipt. Keep the slot reserved.";
  }
  if (a.cancel_requested) return "Wait for the attached worker to finish cleanup. Cancellation alone cannot release this slot.";
  if (a.phase === "VERIFYING") return "Check for a cleanup receipt before reusing the slot.";
  if (a.phase === "RUNNING") return "Wait for terminal evidence. If the worker disconnected, inspect the original attempt.";
  if (a.phase === "STARTING") return "Check dispatch progress. Do not send the input again.";
  return "Check whether the original submission is still active.";
}

function followUp(a, action) {
  if (a.phase !== "HOLD" || !["review", "reconcile"].includes(action)) return null;
  const withdraw = action === "review";
  return styled("details", "manual-step",
    element("summary", withdraw ? "Review withdrawal" : "Review reconciliation"),
    element("p", withdraw
      ? "Only withdraw an abandoned reservation after confirming it never dispatched. This releases the slot."
      : "After inspecting the attempt, use the original host. This can stop a cancelled or timed-out run, remove its container and release the slot."),
    command("roplu " + (withdraw ? "withdraw " : "reconcile ") + a.id));
}

function recoveryView(data) {
  const pending = data.attempts.filter(a => a.phase !== "RELEASED");
  const plans = new Map((data.pending ?? []).map(p => [p.attempt_id, p]));
  const held = pending.filter(a => a.phase === "HOLD").length;
  const staged = pending.filter(a => a.terminal).length;
  byId("recovery-stats").replaceChildren(
    stat("On hold", held, "Still reserved"),
    stat("In progress", pending.length - held, "Other occupied slots"),
    stat("Receipts", staged, "Awaiting release"),
    stat("Free slots", data.capacity.free, data.counts.eligible + " eligible for work")
  );
  const query = queryFor("recovery");
  const phase = byId("recovery-filter").value;
  const rows = pending.filter(a => (!phase || a.phase === phase) &&
    matches(query, a.id, a.task_id, a.resource_id, a.worker_id, a.reason, a.outcome))
    .sort((a, b) => Number(b.phase === "HOLD") - Number(a.phase === "HOLD") ||
      a.created_at.localeCompare(b.created_at));
  const cards = rows.map(a => {
    const plan = plans.get(a.id);
    const action = plan?.phase === a.phase ? plan.action : null;
    const card = styled("article", "recovery-item",
      element("div", element("h2", attemptButton(a.id, a.task_id)),
        element("small", a.worker_id + " · " + a.resource_id + " · ", timestamp(a.updated_at, data.generated_at)),
        styled("div", "phase", badge(a.phase), a.outcome ? badge(a.outcome) : ""),
        ...(a.phase === "HOLD" ? [element("p", a.reason)] : [])),
      element("div", element("p", nextCheck(a, action)), command("roplu attempt " + a.id)));
    const step = followUp(a, action);
    if (step) card.lastChild.append(step);
    return card;
  });
  byId("recovery-count").textContent = cards.length + " of " + pending.length + " pending attempts";
  byId("recovery-list").replaceChildren(...(cards.length ? cards : [styled("p", "empty",
    pending.length ? "No matches. Clear filters to see all pending attempts." : "No occupied slots. There is nothing to recover.")]));
}

function render(data) {
  const { workers, nodes, resources, capacity, backend, generated_at: now } = data;
  const healthy = workers.filter(w => w.effective_health === "OK").length;
  const message = availability(data);
  const note = message ? evidence(data) : null;
  const held = data.attempts.filter(a => a.phase === "HOLD");
  const workersPerNode = new Map();
  for (const { node_id } of workers) {
    workersPerNode.set(node_id, (workersPerNode.get(node_id) || 0) + 1);
  }
  // Build the complete next view before replacing any last-known-good data.
  const views = {
    capacity: [
      stat("Eligible slots", data.counts.eligible, "For new work · " + capacity.total + " total"),
      stat("Free slots", capacity.free, "No reservation"),
      stat("Leased", capacity.leased, "Excludes holds"),
      stat("On hold", capacity.held, "Still reserved")
    ],
    "admission-copy": message ? [element("h2", message[0]), element("p", message[1]), ...(note ? [note] : [])] : [],
    "health-note": [
      element("strong", "Fresh OK reports · " + healthy + " of " + workers.length),
      element("p", "A heartbeat older than " + data.ttl_s +
        " seconds is stale. The last reported health may have changed."),
      element("p", data.drain ? "Local drain is on. New work is paused on all workers." : "Local drain is off.")
    ],
    utilization: slots(data),
    holds: [table(["Task", "Resource", "Hold reason", "Updated"],
      held.map(a => [task(a), a.resource_id, a.reason, timestamp(a.updated_at, now)]),
      "No attempts on hold.")],
    recent: [attempts(data.attempts.slice(0, 6), now)],
    history: historyView(data),
    "nodes-list": [table(["Node", "Workers", "Registered"],
      nodes.map(n => [n.id, workersPerNode.get(n.id) || 0, timestamp(n.created_at)]),
      "No nodes registered.")],
    "workers-list": [table(
      ["Worker", "Node", "Health", "Last heartbeat", "Worker drain", "Reserved CPU", "Reserved memory"],
      workers.map(w => [w.id, w.node_id, badge(w.effective_health),
        w.heartbeat_at ? element("div", timestamp(w.heartbeat_at, now),
          element("small", "Reported " + w.health)) : "Missing",
        w.draining ? "On" : "Off", Number(w.active_cpus.toFixed(3)), w.active_memory_mb + " MB"]),
      "No workers registered.")],
    "resources-list": [table(["Resource", "Worker", "State", "Attempt"],
      resources.map(r => [r.id, r.worker_id, badge(r.state),
        r.attempt_id ? attemptButton(r.attempt_id) : "—"]), "No resources registered.")],
    config: [facts({
      Version: data.version, Backend: backend.name, Profile: backend.profile,
      "Local drain": data.drain ? "On" : "Off",
      "Heartbeat TTL": data.ttl_s + " s"
    })]
  };
  fleetView(data);
  recoveryView(data);
  for (const [id, children] of Object.entries(views)) byId(id).replaceChildren(...children);
  byId("image-value").textContent = backend.image || "No image configured";
  byId("copy-image").disabled = !backend.image;
  const notice = byId("admission");
  if (!message && notice.contains(document.activeElement)) byId("refresh").focus();
  notice.hidden = !message;
  byId("capacity").classList.toggle("unavailable", !data.counts.eligible);
  const updated = byId("updated");
  updated.dateTime = updated.title = now;
  updated.textContent = "Updated " + new Date(now).toLocaleTimeString();
}

function command(text) {
  const local = /^roplu (?:pending|(?:attempt|artifact|withdraw|reconcile) [a-f0-9]{32})$/;
  const remote = /^roplu peer (?:receipt|recover [A-Za-z0-9][A-Za-z0-9_.-]{0,63}) [a-f0-9]{32}$/;
  if (!local.test(text) && !remote.test(text)) {
    return element("span", "Command unavailable");
  }
  const code = element("code", text);
  const feedback = element("small");
  feedback.setAttribute("role", "status");
  const copy = action("Copy", async () => {
    try {
      await navigator.clipboard.writeText(text);
      feedback.textContent = "Copied";
    } catch {
      const range = document.createRange();
      range.selectNodeContents(code);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      feedback.textContent = "Use your device’s Copy command.";
    }
  });
  copy.setAttribute("aria-label", "Copy " + text);
  return styled("div", "command", code, copy, feedback);
}

function guidance(a) {
  if (a.phase === "HOLD") return "The slot stays reserved. " + nextCheck(a,
    snapshot?.pending?.find(p => p.attempt_id === a.id && p.phase === a.phase)?.action);
  if (a.outcome === "FAILED") return "Check the exit code and input revision against the test run.";
  if (a.terminal?.non_execution === "NOT_DISPATCHED") return "Reservation withdrawn before dispatch. No container was created.";
  if (a.terminal?.non_execution === "NEVER_STARTED") {
    return a.phase === "RELEASED" ? "The unstarted container was removed." : "Verify removal of the unstarted container.";
  }
  if (a.outcome === "CANCELLED") return "Cancellation was recorded. Check the cleanup receipt for container removal.";
  if (a.outcome === "TIMEOUT") return "Compare the configured timeout with the event timeline.";
  if (a.outcome === "UNKNOWN") return "The result is uncertain. Review the original evidence before retrying.";
  if (a.cancel_requested && !a.outcome) return "Cancellation requested. Await terminal evidence.";
  return null;
}

function recordView(record, path) {
  const { attempt: a, release, artifact, events } = record;
  const evidence = {
    "Record digest": element("code", record.record_digest),
    "Terminal receipt": a.terminal
      ? a.terminal.non_execution || (a.terminal.outcome + " · Exit " + a.terminal.exit_code) : "Pending",
    "Cleanup receipt": a.terminal?.non_execution === "NOT_DISPATCHED" ? "Not applicable" : a.cleanup?.absent === true ? "Absence confirmed" : "Unconfirmed",
    Artifact: artifact ? badge(artifact.verified === true ? "VERIFIED" : "UNVERIFIED")
      : a.terminal ? "Missing" : "Pending"
  };
  if (a.artifact_digest && a.artifact_digest !== artifact?.digest) {
    evidence["Expected digest"] = element("code", a.artifact_digest);
  }
  if (artifact) {
    evidence["Artifact digest"] = element("code", artifact.digest);
    evidence["Artifact size"] = artifact.size + " bytes";
    if (artifact.verified === true) {
      const download = link("Download artifact", "/api/v1/artifacts/" + encodeURIComponent(a.id));
      download.download = a.id + ".bin";
      evidence.Download = download;
    }
  }
  const review = {};
  const hint = guidance(a);
  if (hint) review["Next check"] = hint;
  review["Inspect locally"] = command("roplu attempt " + a.id);
  if (a.phase === "HOLD") review["Recovery plan"] = command("roplu pending");
  if (artifact?.verified === true) review["Read artifact"] = command("roplu artifact " + a.id);
  return [
    element("h3", a.task_id),
    facts({
      Attempt: element("code", a.id), Phase: badge(a.phase), Outcome: badge(a.outcome),
      [a.phase === "HOLD" ? "Hold reason" : "Release status"]: release.reason,
      "Exit code": a.exit_code, "Cancellation requested": a.cancel_requested ? "Yes" : "No",
      Worker: a.worker_id, Node: a.node_id, Resource: a.resource_id,
      Created: timestamp(a.created_at), Updated: timestamp(a.updated_at),
      Released: timestamp(a.released_at), Revision: element("code", a.input_revision),
      Container: element("code", a.container_id), Image: element("code", a.image),
      Timeout: a.limits ? a.limits.timeout_s + " s" : null
    }),
    element("h3", "Local inspection"),
    facts(review),
    element("h3", "Evidence"),
    facts({ ...evidence, Record: link("Execution record (JSON)", path) }),
    element("h3", "Events"),
    table(["Seq", "Event", "Details", "Time"], events.map(e => [e.seq, e.kind,
      e.detail?.reason ?? e.detail?.outcome ?? (e.detail?.from && "From " + e.detail.from),
      timestamp(e.at)]),
      "No events recorded.")
  ];
}

async function read(path, schema) {
  const response = await fetch(path, { cache: "no-store", signal: AbortSignal.timeout(8000) });
  if (!response.ok) throw new Error("Request failed");
  const data = await response.json();
  if (schema && data.schema !== schema) throw new Error("Unexpected response");
  return data;
}

async function inspect(id) {
  const request = ++inspection;
  const target = byId("record");
  target.textContent = "Loading execution record…";
  if (!detail.open) detail.showModal();
  detail.scrollTop = 0;
  try {
    const path = "/api/v1/attempts/" + encodeURIComponent(id);
    const record = await read(path, "roplu.execution.v1");
    if (record.attempt.id !== id) throw new Error("Unexpected attempt");
    if (request === inspection) target.replaceChildren(...recordView(record, path));
  } catch {
    if (request === inspection) {
      target.replaceChildren("Execution record unavailable. ", action("Retry", () => inspect(id)));
    }
  }
}

function connection() {
  const state = !byId("error").hidden ? (snapshot ? "Stale" : "Offline")
    : paused ? "Paused" : snapshot && deferPolling() ? "Reading snapshot" : snapshot ? "Live" : "Connecting…";
  const status = byId("connection");
  status.dataset.state = state.toUpperCase();
  const label = state === "Live" ? "Auto-refresh · " + interval / 1000 + " s"
    : state === "Stale" ? "Snapshot out of date" : state;
  if (status.textContent !== label) status.textContent = label;
}

function deferPolling() {
  return paused || document.hidden || detail.open ||
    document.activeElement?.closest(".table-wrap, #config, #recovery-list, #pending-command") ||
    !!document.querySelector("#recovery:not([hidden]) details[open]");
}

async function refresh(automatic = false) {
  if (updating) return;
  updating = true;
  const error = byId("error");
  byId("refresh").setAttribute("aria-busy", "true");
  try {
    const data = await read("/api/v1/status", "roplu.v1");
    // Focus can move into a table while the request is in flight.
    if (detail.open || (automatic && deferPolling())) return;
    render(data);
    snapshot = data;
    loadAudit(auditThrough, automatic);
    error.hidden = true;
  } catch {
    error.textContent = snapshot
      ? "Refresh failed. Showing the last successful snapshot. Use Refresh to retry."
      : "Cannot read local status. Check the server and select Refresh to retry.";
    error.hidden = false;
  } finally {
    updating = false;
    byId("refresh").removeAttribute("aria-busy");
    connection();
  }
}

const tabs = document.querySelectorAll("[data-view]");
for (const tab of tabs) {
  tab.addEventListener("click", () => {
    for (const item of tabs) {
      const current = item.dataset.view === tab.dataset.view;
      byId(item.dataset.view).hidden = !current;
      if (current) item.setAttribute("aria-current", "page");
      else item.removeAttribute("aria-current");
    }
    byId("current").textContent = tab.textContent;
    document.title = tab.textContent + " · Roplu";
    if (tab.dataset.view === "audit") loadAudit();
    if (location.hash !== "#" + tab.dataset.view) {
      window.history.replaceState(null, "", "#" + tab.dataset.view);
    }
  });
}

byId("worker-check").addEventListener("click", () => {
  document.querySelector('[data-view="workers"]').click();
  byId("workers-title").focus();
});

byId("recovery-check").addEventListener("click", () => {
  document.querySelector('[data-view="recovery"]').click();
  byId("recovery-title").focus();
});

byId("pending-command").append(command("roplu pending"));
options("audit-filter", "All events", ["RESERVED", "STARTING", "BOUND", "RUNNING",
  "VERIFYING", "CANCEL_REQUESTED", "HOLD", "WITHDRAWN", "RELEASED"]);
byId("older").addEventListener("click", () => loadAudit(auditPage.after));
byId("newer").addEventListener("click", () => {
  const end = auditPage.through + 100;
  loadAudit(end >= snapshot.last_event_seq ? null : end);
});
byId("latest").addEventListener("click", () => loadAudit(null));
for (const mode of Object.keys(fleetModes)) {
  byId("show-" + mode).addEventListener("click", () => {
    if (mode === fleetMode) return;
    byId("show-" + fleetMode).setAttribute("aria-pressed", "false");
    fleetMode = mode;
    byId("show-" + mode).setAttribute("aria-pressed", "true");
    byId("fleet-clear").click();
  });
}
for (const [name, view] of Object.entries({ fleet: fleetView, audit: auditView, recovery: recoveryView })) {
  const input = byId(name + "-search");
  const choice = byId(name + "-filter");
  const update = () => {
    if (name === "fleet") firstPage("Platform /", "Peer /", "Task / Peer");
    if (name === "audit") firstPage("Seq / Event / Attempt");
    if (snapshot) view(snapshot);
  };
  input.addEventListener("input", update);
  choice.addEventListener("change", update);
  if (name === "fleet") {
    byId("kind-filter").addEventListener("change", update);
    byId("peer-filter").addEventListener("change", update);
  }
  byId(name + "-clear").addEventListener("click", () => {
    input.value = choice.value = "";
    if (name === "fleet") byId("kind-filter").value = byId("peer-filter").value = "";
    update();
  });
}

function refilter() {
  firstPage("Attempt history");
  if (snapshot) byId("history").replaceChildren(...historyView(snapshot));
}

search.addEventListener("input", refilter);
filter.addEventListener("change", refilter);
byId("close").addEventListener("click", () => detail.close());
detail.addEventListener("close", () => { inspection++; });
byId("refresh").addEventListener("click", () => refresh());
byId("pause").addEventListener("click", event => {
  paused = !paused;
  event.currentTarget.querySelector(".odd-label").textContent = paused ? "Resume updates" : "Pause updates";
  event.currentTarget.dataset.tip = paused ? "Restart automatic refresh" : "Stop automatic refresh in this tab";
  event.currentTarget.classList.toggle("paused", paused);
  connection();
  if (!paused) refresh();
});

function automaticRefresh() {
  if (!deferPolling()) refresh(true);
}

document.addEventListener("focusin", connection);
document.addEventListener("focusout", () => queueMicrotask(connection));
document.addEventListener("visibilitychange", automaticRefresh);
function openLinkedView() {
  const tab = Array.from(tabs).find(item => "#" + item.dataset.view === location.hash);
  if (tab && !tab.hasAttribute("aria-current")) tab.click();
}
window.addEventListener("hashchange", openLinkedView);
openLinkedView();
preferences(milliseconds => {
  interval = milliseconds;
  clearInterval(timer);
  timer = setInterval(automaticRefresh, interval);
  connection();
});
tooltips();
for (const row of document.querySelectorAll(".endpoints li")) {
  copyValue(row.querySelector("button"), () => row.querySelector("a").href, row.querySelector("small"));
}
copyValue(byId("copy-image"), () => byId("image-value").textContent, document.querySelector(".image-ref small"));
refresh();
