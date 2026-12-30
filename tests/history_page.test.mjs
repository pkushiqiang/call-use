import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {runInNewContext} from "node:vm";

const source = readFileSync(new URL("../call_use/console/history.js", import.meta.url), "utf8");
const consoleSource = readFileSync(new URL("../call_use/console/console.js", import.meta.url), "utf8");

function element() {
  return {
    value: "", nodes: [], handlers: {}, attrs: {}, hidden: false, textContent: "",
    addEventListener(name, handler) { this.handlers[name] = handler; },
    append(...n) { this.nodes.push(...n); },
    replaceChildren(...n) { this.nodes = n; },
    setAttribute(name, value) { this.attrs[name] = value; },
    hasAttribute(name) { return Object.hasOwn(this, name); },
    removeAttribute(name) { delete this[name]; },
  };
}

function page(code, {fetch, storage, confirm = () => true}) {
  const nodes = new Map();
  const $ = (id) => { if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id); };
  const window = {addEventListener() {}, confirm};
  if (storage) window.sessionStorage = storage;
  runInNewContext(code, {
    fetch, AbortController, TextDecoderStream, URL, URLSearchParams, encodeURIComponent,
    document: {getElementById: $, createElement: element, createTextNode: (t) => t},
    window,
  });
  return $;
}

function memoryStorage(initial = {}) {
  const data = new Map(Object.entries(initial));
  return {
    data,
    getItem: (k) => data.get(k) ?? null,
    setItem: (k, v) => data.set(k, v),
    removeItem: (k) => data.delete(k),
  };
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

const CALLS = [
  {id: "call-bbbb2222", started_at: 200, duration_seconds: 65, disposition: "voicemail",
   phone_number: "+12025551235", contact_name: "<b>Vet</b>", turns: 2},
  {id: "call-aaaa1111", started_at: 100, duration_seconds: 9, disposition: "completed",
   phone_number: "+12025551234", contact_name: null, turns: 0},
];
const RECORD = {
  id: "call-bbbb2222", duration_seconds: 65, disposition: "voicemail",
  metadata: {started_at: 200, phone_number: "+12025551235", contact_name: "<b>Vet</b>",
             instructions: "Ask about <script>", llm_model: "gpt-5.4", reasoning_effort: "none"},
  transcript: [{speaker: "agent", text: "Hello"}, {speaker: "callee", text: "<img src=x onerror=1>"}],
  events: [{timestamp: 1, type: "state_change", data: {to: "connected"}}, {type: "call_complete", data: {}}],
};

function api(requests, {listCalls = CALLS} = {}) {
  let calls = [...listCalls];
  return async (path, options) => {
    requests.push([path, options.method, options.headers["X-API-Key"]]);
    if (path === "/history") return Response.json({calls});
    if (path === "/history/call-bbbb2222" && options.method === "DELETE") {
      calls = calls.filter((c) => c.id !== "call-bbbb2222");
      return Response.json({status: "deleted"});
    }
    if (path === "/history/call-bbbb2222") return Response.json(RECORD);
    return new Response("", {status: 404});
  };
}

test("loads the key saved by the console and lists calls as text, newest first", async () => {
  const requests = [];
  const $ = page(source, {fetch: api(requests), storage: memoryStorage({callUseApiKey: "k1"})});
  await flush();
  assert.equal($("key").value, "k1");
  assert.ok(requests.some((r) => JSON.stringify(r) === JSON.stringify(["/history", "GET", "k1"])));
  assert.ok(requests.some(([path, , key]) => path === "/contacts" && key === "k1"));
  assert.equal($("list-status").textContent, "2 calls");
  const [first, second] = $("call-list").nodes;
  const [open] = first.nodes;
  assert.equal(open.nodes[0].textContent, "<b>Vet</b> · +12025551235"); // textContent, not HTML
  assert.match(open.nodes[1].textContent, /Voicemail · 1m 05s$/);
  assert.equal(second.nodes[0].nodes[0].textContent, "+12025551234");
  assert.match(second.nodes[0].nodes[1].textContent, /Completed · 9s$/);
});

test("clicking a call shows its metadata, instructions, transcript and events", async () => {
  const requests = [];
  const $ = page(source, {fetch: api(requests), storage: memoryStorage({callUseApiKey: "k"})});
  await flush();
  await $("call-list").nodes[0].nodes[0].handlers.click();
  assert.equal($("detail").hidden, false);
  assert.equal($("delete-call").hidden, false);
  const meta = $("call-meta").nodes.map((n) => n.textContent);
  assert.ok(meta.includes("Reasoning effort") && meta.includes("none"));
  assert.ok(meta.includes("gpt-5.4") && meta.includes("<b>Vet</b>") && meta.includes("call-bbbb2222"));
  assert.equal($("call-instructions").textContent, "Ask about <script>");
  const bubbles = $("transcript").nodes;
  assert.equal(bubbles.length, 2);
  assert.equal(bubbles[0].className, "message agent");
  assert.equal(bubbles[0].nodes[0].textContent, "AI");
  assert.equal(bubbles[1].nodes[1], "<img src=x onerror=1>"); // a text node
  assert.equal($("event-count").textContent, "2");
  assert.match($("events").nodes[0].textContent, /state_change {"to":"connected"}$/);
  assert.equal($("events").nodes[1].textContent, "call_complete");
  assert.equal($("call-list").nodes[0].className, "selected");
});

test("deleting asks first, removes the call and clears the open details", async () => {
  const requests = [];
  let asked = "";
  const $ = page(source, {
    fetch: api(requests),
    storage: memoryStorage({callUseApiKey: "k"}),
    confirm: (message) => { asked = message; return true; },
  });
  await flush();
  await $("call-list").nodes[0].nodes[0].handlers.click();
  await $("delete-call").handlers.click();
  await flush();
  assert.match(asked, /^Delete the call with <b>Vet<\/b>/);
  assert.ok(requests.some(([p, m]) => p === "/history/call-bbbb2222" && m === "DELETE"));
  assert.equal($("detail").hidden, true);
  assert.equal($("detail-status").textContent, "Call deleted.");
  assert.equal($("call-list").nodes.length, 1);
  assert.equal($("list-status").textContent, "1 calls");
});

test("cancelling the confirmation keeps the call", async () => {
  const requests = [];
  const $ = page(source, {fetch: api(requests), storage: memoryStorage({callUseApiKey: "k"}), confirm: () => false});
  await flush();
  await $("call-list").nodes[1].nodes[1].handlers.click();
  assert.ok(!requests.some(([, m]) => m === "DELETE"));
});

test("entering a key saves it for the tab; a wrong key is reported", async () => {
  const storage = memoryStorage();
  const $ = page(source, {fetch: async () => new Response("", {status: 401}), storage});
  assert.equal($("list-status").textContent, "");
  $("key").value = "bad";
  await $("key").handlers.change();
  await flush();
  assert.equal(storage.data.get("callUseApiKey"), "bad");
  assert.equal($("list-status").textContent, "API key not accepted.");
  assert.deepEqual($("call-list").nodes, []);
});

test("a call removed elsewhere shows a clear message", async () => {
  const $ = page(source, {
    fetch: api([], {listCalls: [{...CALLS[1]}]}),
    storage: memoryStorage({callUseApiKey: "k"}),
  });
  await flush();
  await $("call-list").nodes[0].nodes[0].handlers.click();
  assert.equal($("detail-status").textContent, "This call is no longer in the history.");
  assert.equal($("detail").hidden, true);
});

test("the console reuses the key saved for this tab", async () => {
  const requests = [];
  const $ = page(consoleSource, {
    fetch: async (path, options) => {
      requests.push([path, options.headers["X-API-Key"]]);
      return Response.json({livekit_url: "wss://x", llm_model: "gpt-4o", reasoning_effort: "default"});
    },
    storage: memoryStorage({callUseApiKey: "tab-key"}),
  });
  await flush();
  assert.equal($("key").value, "tab-key");
  assert.deepEqual(requests, [["/console-config", "tab-key"]]);
  assert.equal($("llm-model").textContent, "gpt-4o");
});

test("pages still work when tab storage is blocked", async () => {
  const blocked = {getItem() { throw new Error("no"); }, setItem() { throw new Error("no"); }, removeItem() { throw new Error("no"); }};
  const $ = page(source, {fetch: api([]), storage: blocked});
  $("key").value = "k";
  await $("key").handlers.change();
  await flush();
  assert.equal($("list-status").textContent, "2 calls");
  $("key").value = "";
  await $("key").handlers.change();
  assert.equal($("list-status").textContent, "Enter your API key to load calls.");
});

// ---- filters ----

function at(y, m, d, hh = 12) {
  return new Date(y, m - 1, d, hh).getTime() / 1000;
}

const FILTER_CALLS = [
  {id: "call-00000001", started_at: at(2026, 12, 29, 20), duration_seconds: 68, disposition: "failed",
   phone_number: "+19797395731", contact_name: "me"},
  {id: "call-00000002", started_at: at(2026, 12, 29, 15), duration_seconds: 353, disposition: "completed",
   phone_number: "+12069722695", contact_name: "Dentist"},
  {id: "call-00000003", started_at: at(2026, 12, 28, 9), duration_seconds: 12, disposition: "voicemail",
   phone_number: "+19795874060", contact_name: null},
  {id: "call-00000004", started_at: at(2026, 12, 1, 9), duration_seconds: 900, disposition: "completed",
   phone_number: "+12069722695", contact_name: null},
  {id: "call-00000005", started_at: at(2026, 11, 30, 9), duration_seconds: null, disposition: "error",
   phone_number: null, contact_name: null},
];

const CONTACTS = [
  {id: "c1", name: "Dentist", phone: "+12069722695", notes: ""},
  {id: "c2", name: "<i>me</i>", phone: "+19797395731", notes: ""},
];

async function filterPage({contacts = CONTACTS} = {}) {
  const $ = page(source, {
    fetch: async (path) => {
      if (path === "/contacts") {
        return contacts ? Response.json({contacts}) : new Response("", {status: 500});
      }
      return Response.json({calls: FILTER_CALLS});
    },
    storage: memoryStorage({callUseApiKey: "k"}),
  });
  await flush();
  const shown = () => $("call-list").nodes.map((li) => li.nodes[0].nodes[0].textContent);
  const set = (id, value, event = "change") => { $(id).value = value; $(id).handlers[event](); };
  return {$, shown, set};
}

test("the phone filter matches digits in any format", async () => {
  const {$, shown, set} = await filterPage();
  assert.equal(shown().length, 5);
  assert.equal($("list-status").textContent, "5 calls");

  set("search", "(206) 972", "input");
  assert.deepEqual(shown(), ["Dentist · +12069722695", "+12069722695"]);
  assert.equal($("list-status").textContent, "2 of 5 calls");

  set("search", "+1 979", "input");
  assert.equal(shown().length, 2);

  set("search", "nobody", "input"); // letters are not a phone number
  assert.deepEqual(shown(), []);
  assert.equal($("list-status").textContent, "No calls match these filters (5 in total).");
});

test("filter by result and by duration range", async () => {
  const {shown, set} = await filterPage();
  set("filter-result", "completed");
  assert.equal(shown().length, 2);
  set("filter-duration", "600-");
  assert.deepEqual(shown(), ["+12069722695"]);
  set("filter-result", "");
  set("filter-duration", "0-30");
  assert.deepEqual(shown(), ["+19795874060"]);
  set("filter-duration", "30-120");
  assert.deepEqual(shown(), ["me · +19797395731"]);
  set("filter-duration", "120-600");
  assert.deepEqual(shown(), ["Dentist · +12069722695"]);
});

test("filter by start date range, inclusive of both days", async () => {
  const {shown, set} = await filterPage();
  set("filter-from", "2026-12-29");
  assert.equal(shown().length, 2);
  set("filter-from", "2026-12-28");
  set("filter-to", "2026-12-28");
  assert.deepEqual(shown(), ["+19795874060"]);
  set("filter-from", "");
  set("filter-to", "2026-12-01");
  assert.equal(shown().length, 2); // Dec 1 and Nov 30
  set("filter-to", "not-a-date");
  assert.equal(shown().length, 5);
});

test("filters combine and Clear filters resets them", async () => {
  const {$, shown, set} = await filterPage();
  set("search", "206", "input");
  set("filter-result", "completed");
  set("filter-from", "2026-12-15");
  assert.deepEqual(shown(), ["Dentist · +12069722695"]);
  $("clear-filters").handlers.click();
  assert.equal(shown().length, 5);
  for (const id of ["search", "filter-result", "filter-duration", "filter-from", "filter-to"]) {
    assert.equal($(id).value, "");
  }
  let prevented = false;
  $("filters").handlers.submit({preventDefault() { prevented = true; }});
  assert.ok(prevented);
});

test("saved contacts are offered as phone suggestions; picking one filters by its number", async () => {
  const {$, shown, set} = await filterPage();
  const options = $("contact-options").nodes;
  assert.deepEqual(options.map((o) => [o.value, o.label, o.textContent]), [
    ["+12069722695", "Dentist", "Dentist"],
    ["+19797395731", "<i>me</i>", "<i>me</i>"], // plain text, never HTML
  ]);
  set("search", options[0].value, "input"); // what the browser does when a suggestion is picked
  assert.deepEqual(shown(), ["Dentist · +12069722695", "+12069722695"]);
});

test("the phone filter still works when contacts can't be loaded", async () => {
  const {$, shown, set} = await filterPage({contacts: null});
  assert.deepEqual($("contact-options").nodes, []);
  set("search", "979 739", "input");
  assert.deepEqual(shown(), ["me · +19797395731"]);
});

test("focusing the phone box reloads contact suggestions added elsewhere", async () => {
  let contacts = CONTACTS.slice(0, 1);
  const $ = page(source, {
    fetch: async (path) => (path === "/contacts" ? Response.json({contacts}) : Response.json({calls: FILTER_CALLS})),
    storage: memoryStorage({callUseApiKey: "k"}),
  });
  await flush();
  assert.equal($("contact-options").nodes.length, 1);
  contacts = [...CONTACTS, {id: "c3", name: "huiqin", phone: "+19795874060", notes: ""}];
  $("search").handlers.focus();
  await flush();
  assert.deepEqual($("contact-options").nodes.map((o) => o.label), ["Dentist", "<i>me</i>", "huiqin"]);
});

test("focusing the phone box without a key does not call the API", async () => {
  const requests = [];
  const $ = page(source, {fetch: async (path) => { requests.push(path); return Response.json({}); }});
  $("search").handlers.focus();
  await flush();
  assert.deepEqual(requests, []);
});
