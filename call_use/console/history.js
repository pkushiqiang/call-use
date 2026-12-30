"use strict";

// Call history page. Everything shown here comes from call records, which include
// what the other party said, so it is only ever inserted with textContent.

const $ = (id) => document.getElementById(id);
const resultNames = {
  completed: "Completed", failed: "Failed", no_answer: "No answer", busy: "Busy",
  voicemail: "Voicemail", timeout: "Timed out", cancelled: "Cancelled", error: "Error",
};
const speakerNames = {agent: "AI", callee: "Phone", operator: "You"};
let calls = [];
let selectedId = null;

function savedKey() {
  try {
    return window.sessionStorage?.getItem("callUseApiKey") || "";
  } catch {
    return "";
  }
}

function saveKey(value) {
  try {
    if (value) window.sessionStorage?.setItem("callUseApiKey", value);
    else window.sessionStorage?.removeItem("callUseApiKey");
  } catch {
    // Storage unavailable: the key just has to be re-entered on each page.
  }
}

async function request(path, method) {
  const response = await fetch(path, {
    method: method || "GET", headers: {"X-API-Key": $("key").value}, cache: "no-store",
  });
  if (!response.ok) {
    const error = new Error(
      response.status === 401 ? "API key not accepted." : `Request failed (HTTP ${response.status}).`,
    );
    error.status = response.status;
    throw error;
  }
  return response;
}

function formatTime(seconds) {
  if (typeof seconds !== "number") return "Unknown time";
  return new Date(seconds * 1000).toLocaleString();
}

function formatDuration(seconds) {
  if (typeof seconds !== "number") return "–";
  const total = Math.round(seconds);
  const minutes = Math.floor(total / 60);
  return minutes ? `${minutes}m ${String(total % 60).padStart(2, "0")}s` : `${total}s`;
}

function who(call) {
  return call.contact_name ? `${call.contact_name} · ${call.phone_number ?? ""}` : (call.phone_number ?? "Unknown number");
}

// ---- Filters (all client-side over the loaded list) ----

function digits(text) {
  return String(text ?? "").replace(/\D/g, "");
}

// "YYYY-MM-DD" from a date input -> local-time seconds; null when empty/invalid.
function dayStart(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || "");
  if (!match) return null;
  return new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3])).getTime() / 1000;
}

function currentFilters() {
  const [minText, maxText] = ($("filter-duration").value || "-").split("-");
  const from = dayStart($("filter-from").value);
  const to = dayStart($("filter-to").value);
  return {
    query: ($("search").value || "").trim(),
    result: $("filter-result").value || "",
    minDuration: minText === "" ? null : Number(minText),
    maxDuration: maxText === "" ? null : Number(maxText),
    from,
    to: to === null ? null : to + 24 * 60 * 60, // inclusive: up to the end of that day
  };
}

function matches(call, filters) {
  if (filters.query) {
    const queryDigits = digits(filters.query);
    if (!queryDigits || !digits(call.phone_number).includes(queryDigits)) return false;
  }
  if (filters.result && call.disposition !== filters.result) return false;
  if (filters.minDuration !== null || filters.maxDuration !== null) {
    if (typeof call.duration_seconds !== "number") return false;
    if (filters.minDuration !== null && call.duration_seconds < filters.minDuration) return false;
    if (filters.maxDuration !== null && call.duration_seconds >= filters.maxDuration) return false;
  }
  if (filters.from !== null && !(call.started_at >= filters.from)) return false;
  if (filters.to !== null && !(call.started_at < filters.to)) return false;
  return true;
}

function filterActive(filters) {
  return Boolean(filters.query || filters.result || filters.minDuration !== null ||
    filters.maxDuration !== null || filters.from !== null || filters.to !== null);
}

function updateStatus() {
  if (!calls.length) return;
  const filters = currentFilters();
  const shown = calls.filter((call) => matches(call, filters)).length;
  if (!filterActive(filters)) $("list-status").textContent = `${calls.length} calls`;
  else if (!shown) $("list-status").textContent = `No calls match these filters (${calls.length} in total).`;
  else $("list-status").textContent = `${shown} of ${calls.length} calls`;
}

function renderList() {
  const filters = currentFilters();
  const items = calls.filter((call) => matches(call, filters)).map((call) => {
    const item = document.createElement("li");
    if (call.id === selectedId) item.className = "selected";
    const open = document.createElement("button");
    open.type = "button";
    open.className = "call-open";
    const title = document.createElement("strong");
    title.textContent = who(call);
    const line = document.createElement("span");
    line.className = "call-line";
    line.textContent = `${formatTime(call.started_at)} · ${resultNames[call.disposition] ?? call.disposition ?? "Unknown"}` +
      ` · ${formatDuration(call.duration_seconds)}`;
    open.append(title, line);
    open.addEventListener("click", () => selectCall(call.id));
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "Delete";
    remove.setAttribute("aria-label", `Delete call with ${who(call)}`);
    remove.addEventListener("click", () => deleteCall(call));
    item.append(open, remove);
    return item;
  });
  $("call-list").replaceChildren(...items);
  updateStatus();
}

// Saved contacts become suggestions for the Phone filter: picking one fills in its number.
async function loadContactOptions() {
  try {
    const {contacts} = await (await request("/contacts")).json();
    $("contact-options").replaceChildren(...contacts.map((contact) => {
      const option = document.createElement("option");
      option.value = contact.phone;
      option.label = contact.name;
      option.textContent = contact.name;
      return option;
    }));
  } catch {
    // Suggestions are optional; typing a number still works.
  }
}

async function loadCalls() {
  if (!$("key").value) {
    $("list-status").textContent = "Enter your API key to load calls.";
    return;
  }
  $("list-status").textContent = "Loading…";
  void loadContactOptions();
  try {
    calls = (await (await request("/history")).json()).calls;
    $("list-status").textContent = calls.length ? `${calls.length} calls` : "No calls yet.";
    if (selectedId && !calls.some((c) => c.id === selectedId)) clearDetail();
  } catch (error) {
    calls = [];
    $("list-status").textContent = error.message;
  }
  renderList();
}

function clearDetail(message) {
  selectedId = null;
  $("detail").hidden = true;
  $("delete-call").hidden = true;
  $("detail-status").textContent = message || "Select a call to see its details.";
  renderList();
}

function metaRow(label, value) {
  const term = document.createElement("dt");
  term.textContent = label;
  const detail = document.createElement("dd");
  detail.textContent = value ?? "–";
  return [term, detail];
}

function renderDetail(record) {
  const meta = record.metadata || {};
  $("call-meta").replaceChildren(
    ...metaRow("Started", formatTime(meta.started_at)),
    ...metaRow("Duration", formatDuration(record.duration_seconds)),
    ...metaRow("Result", resultNames[record.disposition] ?? record.disposition),
    ...metaRow("Contact", meta.contact_name),
    ...metaRow("Phone", meta.phone_number),
    ...metaRow("Caller ID", meta.caller_id),
    ...metaRow("LLM", meta.llm_model),
    ...metaRow("Reasoning effort", meta.reasoning_effort),
    ...metaRow("Call ID", record.id),
  );
  $("call-instructions").textContent = meta.instructions || "Not recorded for this call.";

  const turns = Array.isArray(record.transcript) ? record.transcript : [];
  const bubbles = turns.map((turn) => {
    const bubble = document.createElement("div");
    const speaker = Object.hasOwn(speakerNames, turn.speaker) ? turn.speaker : "callee";
    bubble.className = "message " + speaker;
    const label = document.createElement("strong");
    label.textContent = speakerNames[turn.speaker] ?? String(turn.speaker ?? "Unknown");
    bubble.append(label, document.createTextNode(String(turn.text ?? "")));
    return bubble;
  });
  if (!bubbles.length) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.textContent = "No conversation was recorded.";
    bubbles.push(empty);
  }
  $("transcript").replaceChildren(...bubbles);

  const events = Array.isArray(record.events) ? record.events : [];
  $("event-count").textContent = String(events.length);
  $("events").replaceChildren(...events.map((event) => {
    const item = document.createElement("li");
    const time = typeof event.timestamp === "number" ? new Date(event.timestamp * 1000).toLocaleTimeString() : "";
    const data = event.data && Object.keys(event.data).length ? " " + JSON.stringify(event.data) : "";
    item.textContent = `${time} ${event.type ?? "event"}${data}`.trim();
    return item;
  }));

  $("detail-status").textContent = "";
  $("detail").hidden = false;
  $("delete-call").hidden = false;
}

async function selectCall(id) {
  selectedId = id;
  renderList();
  $("detail-status").textContent = "Loading…";
  try {
    const record = await (await request(`/history/${encodeURIComponent(id)}`)).json();
    if (selectedId !== id) return;
    renderDetail(record);
  } catch (error) {
    if (selectedId !== id) return;
    $("detail").hidden = true;
    $("delete-call").hidden = true;
    $("detail-status").textContent = error.status === 404 ? "This call is no longer in the history." : error.message;
  }
}

async function deleteCall(call) {
  if (!window.confirm(`Delete the call with ${who(call)} from ${formatTime(call.started_at)}? This cannot be undone.`)) return;
  try {
    await request(`/history/${encodeURIComponent(call.id)}`, "DELETE");
  } catch (error) {
    if (error.status !== 404) {
      $("list-status").textContent = error.message;
      return;
    }
  }
  if (selectedId === call.id) clearDetail("Call deleted.");
  await loadCalls();
}

$("key").addEventListener("change", async () => {
  saveKey($("key").value);
  await loadCalls();
});
$("refresh").addEventListener("click", () => loadCalls());
// Pick up contacts added in another tab without reloading the page.
$("search").addEventListener("focus", () => {
  if ($("key").value) void loadContactOptions();
});
for (const id of ["search", "filter-from", "filter-to"]) $(id).addEventListener("input", () => renderList());
for (const id of ["filter-result", "filter-duration", "filter-from", "filter-to"]) {
  $(id).addEventListener("change", () => renderList());
}
$("filters").addEventListener("submit", (event) => event.preventDefault());
$("clear-filters").addEventListener("click", () => {
  for (const id of ["search", "filter-result", "filter-duration", "filter-from", "filter-to"]) $(id).value = "";
  renderList();
});
$("delete-call").addEventListener("click", () => {
  const call = calls.find((c) => c.id === selectedId);
  if (call) void deleteCall(call);
});

if (savedKey()) {
  $("key").value = savedKey();
  void loadCalls();
}
