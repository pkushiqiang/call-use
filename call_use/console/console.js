"use strict";

const $ = (id) => document.getElementById(id);
const stateNames = {
  dialing: "Dialing", connected: "AI active", human_takeover: "Human takeover",
  awaiting_approval: "Awaiting approval", ended: "Call ended", ending: "End requested",
};
// The API key is kept for this browser tab only, so it survives moving between
// the console and the history page but not closing the tab.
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

let current = null;
let starting = false;
let contacts = [];
let selected = null;

async function request(key, path, body, signal, method) {
  const headers = {"X-API-Key": key};
  const options = {headers, signal, cache: "no-store"};
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    options.method = "POST";
    options.body = JSON.stringify(body);
  }
  if (method) options.method = method;
  const response = await fetch(path, options);
  if (!response.ok) {
    const error = new Error(`Request failed (HTTP ${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return response;
}

function render() {
  const state = current?.state;
  const busy = starting || Boolean(current?.busy);
  const active = state && state !== "ended";
  const canSend = state === "connected" && !busy && !current.sending;
  $("start").disabled = busy || Boolean(active);
  $("note").disabled = !canSend;
  $("send").disabled = !canSend;
  $("takeover").disabled = busy || !["connected", "awaiting_approval"].includes(state);
  $("resume").disabled = busy || state !== "human_takeover";
  $("end").disabled = busy || !active || ["dialing", "ending"].includes(state);
  $("listen").hidden = !active || ["ending", "human_takeover"].includes(state) ||
    !$("listen").hasAttribute("href");
  $("join").hidden = state !== "human_takeover" || !$("join").hasAttribute("href");
  $("status").textContent = starting ? "Starting call…" : (stateNames[state] ?? "No call started");
}

function appendMessage(speaker, message) {
  const labels = {operator: "You · instruction sent", agent: "AI · spoken reply", callee: "Phone"};
  const bubble = document.createElement("div");
  bubble.className = "message " + speaker;
  const label = document.createElement("strong");
  label.textContent = labels[speaker];
  bubble.append(label, document.createTextNode(message));
  $("messages").append(bubble);
  $("messages").scrollTop = $("messages").scrollHeight;
}

function meetLink(url, token) {
  const meet = new URL("https://meet.livekit.io/custom/");
  meet.search = new URLSearchParams({liveKitUrl: url, token}).toString();
  return meet.href;
}

function finish(call) {
  call.state = "ended";
  call.abort.abort();
  $("stream-status").textContent = "Live transcript ended.";
  $("listen").removeAttribute("href");
  $("join").removeAttribute("href");
  render();
}

async function pollState(call) {
  const path = `/calls/${call.id}`;
  while (!call.abort.signal.aborted) {
    try {
      const revision = call.revision;
      const response = await request(call.key, path, undefined, call.abort.signal);
      const {state} = await response.json();
      if (call.abort.signal.aborted) return;
      call.seenRoom = true;
      if (state === "ended") {
        finish(call);
        return;
      }
      // A control action has its own acknowledgment; don't overwrite it with a stale poll.
      if (!call.busy && call.revision === revision && Object.hasOwn(stateNames, state)) {
        call.state = state;
        render();
      }
    } catch (error) {
      if (call.abort.signal.aborted) return;
      if (error.status === 404 && call.state === "ending") return; // Cancel removes the registry entry.
      if (error.status === 404 && call.seenRoom && !call.busy) {
        finish(call);
        return;
      }
      if (error.status !== 404) $("error").textContent = "Call status unavailable. Retrying…";
    }
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
}

async function readTranscript(call) {
  const signal = call.abort.signal;
  while (!signal.aborted) {
    try {
      const response = await request(call.key, `/calls/${call.id}/events`, undefined, signal);
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let pending = "";
      try {
        while (!signal.aborted) {
          const {done, value} = await reader.read();
          if (done || signal.aborted) break;
          const lines = (pending + value).split("\n");
          pending = lines.pop();
          for (const line of lines) {
            const event = JSON.parse(line);
            if (event.type === "ready") $("stream-status").textContent = "Live transcript connected.";
            if (event.type === "transcript" && ["agent", "callee"].includes(event.speaker)) {
              appendMessage(event.speaker, event.text);
            }
            if (event.type === "ended") {
              finish(call);
              return;
            }
          }
        }
      } finally {
        reader.releaseLock();
      }
    } catch {
      if (signal.aborted) return;
    }
    if (!signal.aborted) {
      $("stream-status").textContent = "Waiting for live transcript. Retrying…";
      await new Promise((resolve) => setTimeout(resolve, 2500));
    }
  }
}

// ---- Model settings ----

let configKey = null;

async function loadConfig(key) {
  const response = await request(key, "/console-config");
  const config = await response.json();
  $("llm-model").textContent = config.llm_model || "unknown";
  $("reasoning-effort").textContent = config.reasoning_effort || "default";
  configKey = key;
  return config;
}

async function refreshModelInfo() {
  const key = $("key").value;
  if (!key || key === configKey) return;
  try {
    await loadConfig(key);
  } catch (error) {
    $("llm-model").textContent = error.status === 401 ? "API key not accepted" : "Unavailable";
    $("reasoning-effort").textContent = "–";
    configKey = null;
  }
}

$("key").addEventListener("change", async () => {
  saveKey($("key").value);
  await refreshModelInfo();
});

// ---- Contacts ----

function selectContact(contact) {
  selected = contact;
  if (contact) $("phone").value = contact.phone;
  $("selected-contact").textContent = contact ? `Calling ${contact.name}` : "";
  renderContacts();
}

function renderContacts() {
  const items = contacts.map((contact) => {
    const item = document.createElement("li");
    if (selected?.id === contact.id) item.className = "selected";
    const who = document.createElement("span");
    who.className = "who";
    const name = document.createElement("strong");
    name.textContent = contact.name;
    who.append(name, document.createTextNode(" · " + contact.phone));
    if (contact.notes) {
      const notes = document.createElement("span");
      notes.className = "notes";
      notes.textContent = contact.notes;
      who.append(notes);
    }
    const call = document.createElement("button");
    call.type = "button";
    call.textContent = "Call";
    call.addEventListener("click", () => selectContact(contact));
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "Delete";
    remove.addEventListener("click", () => deleteContact(contact));
    item.append(who, call, remove);
    return item;
  });
  $("contact-list").replaceChildren(...items);
}

async function loadContacts() {
  const key = $("key").value;
  if (!key) {
    $("contacts-status").textContent = "Enter your API key first.";
    return;
  }
  $("contacts-status").textContent = "Loading…";
  try {
    const response = await request(key, "/contacts");
    contacts = (await response.json()).contacts;
    void refreshModelInfo();
    if (selected && !contacts.some((c) => c.id === selected.id)) selectContact(null);
    renderContacts();
    $("contacts-status").textContent = contacts.length ? `${contacts.length} contacts` : "No contacts yet.";
  } catch (error) {
    $("contacts-status").textContent = error.message;
  }
}

async function deleteContact(contact) {
  if (!window.confirm(`Delete ${contact.name}?`)) return;
  try {
    await request($("key").value, `/contacts/${encodeURIComponent(contact.id)}`, undefined, undefined, "DELETE");
    if (selected?.id === contact.id) selectContact(null);
  } catch (error) {
    $("contacts-status").textContent = error.message;
    return;
  }
  await loadContacts();
}

function setContactsExpanded(expanded) {
  const button = $("toggle-contacts");
  $("contacts-body").hidden = !expanded;
  button.setAttribute("aria-expanded", String(expanded)); // CSS rotates the chevron
  button.setAttribute("aria-label", expanded ? "Collapse contacts" : "Expand contacts");
  try {
    window.localStorage?.setItem("contactsCollapsed", expanded ? "0" : "1");
  } catch {
    // Storage can be unavailable (private mode); the toggle still works.
  }
}

$("toggle-contacts").addEventListener("click", () => {
  setContactsExpanded($("contacts-body").hidden);
});
try {
  if (window.localStorage?.getItem("contactsCollapsed") === "1") setContactsExpanded(false);
} catch {
  // Ignore unavailable storage and keep the default (expanded).
}

$("load-contacts").addEventListener("click", () => loadContacts());
$("phone").addEventListener("input", () => {
  if (selected && $("phone").value.trim() !== selected.phone) selectContact(null);
});
$("add-contact").addEventListener("submit", async (event) => {
  event.preventDefault();
  const key = $("key").value;
  const body = {
    name: $("contact-name").value.trim(),
    phone: $("contact-phone").value.trim(),
    notes: $("contact-notes").value.trim(),
  };
  if (!key) {
    $("contacts-status").textContent = "Enter your API key first.";
    return;
  }
  if (!body.name || !body.phone) return;
  try {
    await request(key, "/contacts", body);
    $("contact-name").value = "";
    $("contact-phone").value = "";
    $("contact-notes").value = "";
  } catch (error) {
    const reason = error.status === 400 ? " Check the phone number (+1 E.164, e.g. +14155550123)." : "";
    $("contacts-status").textContent = error.message + reason;
    return;
  }
  await loadContacts();
});

$("dial").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (starting || (current && current.state !== "ended")) return;
  const key = $("key").value;
  const phone = $("phone").value.trim();
  const instructions = $("instructions").value.trim();
  if (!key) {
    $("error").textContent = "Enter your API key at the top first.";
    return;
  }
  if (!phone || !instructions) return;
  starting = true;
  $("error").textContent = "";
  render();
  try {
    const {livekit_url: url} = await loadConfig(key);
    if (!url) throw new Error("Set LIVEKIT_URL on the server before starting a call.");
    const payload = {phone_number: phone, instructions};
    if (selected && selected.phone === phone) {
      payload.user_info = {contact_name: selected.name};
      if (selected.notes) payload.user_info.contact_notes = selected.notes;
    }
    const response = await request(key, "/calls", payload);
    const data = await response.json();
    const call = {
      key, url, id: data.task_id, state: "dialing", revision: 0, abort: new AbortController(),
    };
    current = call;
    $("messages").replaceChildren();
    $("chat-status").textContent = "";
    $("stream-status").textContent = "Connecting to the live transcript…";
    $("note").value = "";
    $("listen").href = meetLink(url, data.livekit_token);
    void pollState(call);
    void readTranscript(call);
  } catch (error) {
    $("error").textContent = error.message + " Check call status before retrying.";
  } finally {
    starting = false;
    render();
  }
});

$("chat").addEventListener("submit", async (event) => {
  event.preventDefault();
  const call = current;
  const message = $("note").value.trim();
  if (!message || call?.state !== "connected" || call.busy || call.sending) return;
  call.sending = true;
  $("chat-status").textContent = "Sending…";
  render();
  try {
    await request(call.key, `/calls/${call.id}/inject`, {message});
    if (current !== call) return;
    appendMessage("operator", message);
    $("note").value = "";
    $("chat-status").textContent = "Sent to the call. The AI's spoken replies appear above.";
  } catch (error) {
    if (current === call) $("chat-status").textContent = error.message + " Your note was kept.";
  } finally {
    call.sending = false;
    render();
  }
});

async function control(action) {
  const call = current;
  if (!call || call.busy || call.state === "ended") return;
  call.busy = true;
  call.revision += 1;
  $("error").textContent = "";
  render();
  try {
    const response = await request(call.key, `/calls/${call.id}/${action}`, {});
    const result = await response.json();
    if (call.abort.signal.aborted) return;
    if (action === "takeover") {
      call.state = "human_takeover";
      $("join").href = meetLink(call.url, result.takeover_token);
    } else if (action === "resume") {
      call.state = "connected";
      $("join").removeAttribute("href");
    } else {
      call.state = "ending";
      $("stream-status").textContent = "End requested. Waiting for hangup confirmation…";
    }
  } catch (error) {
    if (current === call) $("error").textContent = error.message;
  } finally {
    call.busy = false;
    render();
  }
}

$("takeover").addEventListener("click", () => control("takeover"));
$("resume").addEventListener("click", () => control("resume"));
$("end").addEventListener("click", () => control("cancel"));
window.addEventListener("pagehide", () => current?.abort.abort());
render();
if (!$("key").value && savedKey()) {
  $("key").value = savedKey();
  void refreshModelInfo();
}
