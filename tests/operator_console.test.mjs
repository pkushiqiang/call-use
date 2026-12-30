import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {runInNewContext} from "node:vm";

const source = readFileSync(new URL("../call_use/console/console.js", import.meta.url), "utf8");

function browser(fetch) {
  function element() {
    return {
      value: "", nodes: [], handlers: {},
      addEventListener(name, handler) { this.handlers[name] = handler; },
      append(...nodes) { this.nodes.push(...nodes); },
      replaceChildren() { this.nodes = []; },
      hasAttribute(name) { return Object.hasOwn(this, name); },
      removeAttribute(name) { delete this[name]; },
    };
  }
  const nodes = new Map();
  const lookup = (id) => {
    if (!nodes.has(id)) nodes.set(id, element());
    return nodes.get(id);
  };
  const context = runInNewContext(source + "\n({ render, readTranscript, setCall: c => current = c })", {
    fetch, AbortController, TextDecoderStream, URL, URLSearchParams,
    document: {getElementById: lookup, createElement: element, createTextNode: (text) => text},
    window: {addEventListener() {}},
  });
  return {lookup, ...context};
}

test("sends an authenticated instruction and displays the agent's spoken reply as text", async () => {
  const requests = [];
  const api = browser(async (path, options) => {
    requests.push([path, options]);
    if (path.endsWith("/inject")) return Response.json({status: "sent"});
    assert.equal(path, "/calls/call-test/events");
    const frames = new ReadableStream({
      start(controller) {
        const encoder = new TextEncoder();
        controller.enqueue(encoder.encode('{"type":"transcript","speaker":"agent","text":"Cre'));
        controller.enqueue(encoder.encode('dit? <b>yes</b>"}\n{"type":"ended"}\n'));
        controller.close();
      },
    });
    return new Response(frames);
  });
  assert.equal(api.lookup("send").disabled, true);
  const call = {key: "mock-key", id: "call-test", state: "connected", abort: new AbortController()};
  api.setCall(call);
  api.render();
  assert.equal(api.lookup("send").disabled, false);
  api.lookup("note").value = "Ask for a credit";
  await api.lookup("chat").handlers.submit({preventDefault() {}});
  assert.equal(requests[0][0], "/calls/call-test/inject");
  assert.equal(requests[0][1].headers["X-API-Key"], "mock-key");
  assert.deepEqual(JSON.parse(requests[0][1].body), {message: "Ask for a credit"});
  await api.readTranscript(call);
  const [note, reply] = api.lookup("messages").nodes;
  assert.equal(note.nodes[1], "Ask for a credit");
  assert.equal(reply.nodes[0].textContent, "AI · spoken reply");
  assert.equal(reply.nodes[1], "Credit? <b>yes</b>");
  assert.equal(api.lookup("send").disabled, true);
});

test("does not send while paused and preserves the draft if sending fails", async () => {
  let requests = 0;
  const api = browser(async () => {
    requests += 1;
    return new Response(null, {status: 409});
  });
  const call = {key: "mock-key", id: "call-test", state: "human_takeover"};
  api.setCall(call);
  api.lookup("note").value = "Ask for a credit";
  const submit = () => api.lookup("chat").handlers.submit({preventDefault() {}});
  await submit();
  assert.equal(requests, 0);
  call.state = "connected";
  await submit();
  assert.equal(requests, 1);
  assert.equal(api.lookup("note").value, "Ask for a credit");
  assert.match(api.lookup("chat-status").textContent, /HTTP 409.*note was kept/);
  assert.equal(api.lookup("messages").nodes.length, 0);
});

test("loads contacts as text, and calling one sends its name and notes with the call", async () => {
  const requests = [];
  const contacts = [
    {id: "c1", name: "<img src=x onerror=alert(1)>", phone: "+12025551234", notes: "Ask for Dr. Lee"},
    {id: "c2", name: "Plumber", phone: "+12025551235", notes: ""},
  ];
  const fetch = async (path, options) => {
    requests.push([path, options]);
    if (path === "/contacts") return Response.json({contacts});
    if (path === "/console-config") return Response.json({livekit_url: "wss://example.test"});
    if (path === "/calls") return Response.json({task_id: "call-1", livekit_token: "t"});
    return new Promise(() => {}); // status poll + transcript stream stay pending
  };
  const nodes = new Map();
  function element() {
    return {
      value: "", nodes: [], handlers: {},
      addEventListener(name, handler) { this.handlers[name] = handler; },
      append(...n) { this.nodes.push(...n); },
      replaceChildren(...n) { this.nodes = n; },
      hasAttribute(name) { return Object.hasOwn(this, name); },
      removeAttribute(name) { delete this[name]; },
    };
  }
  const $ = (id) => { if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id); };
  runInNewContext(source, {
    fetch, AbortController, TextDecoderStream, URL, URLSearchParams, encodeURIComponent,
    document: {getElementById: $, createElement: element, createTextNode: (text) => text},
    window: {addEventListener() {}, confirm: () => true},
    setTimeout,
  });

  $("key").value = "secret";
  await $("load-contacts").handlers.click();
  assert.equal(requests[0][0], "/contacts");
  assert.equal(requests[0][1].headers["X-API-Key"], "secret");
  const items = $("contact-list").nodes;
  assert.equal(items.length, 2);
  const [who, callButton] = items[0].nodes;
  assert.equal(who.nodes[0].textContent, contacts[0].name); // textContent, never innerHTML
  assert.equal($("contacts-status").textContent, "2 contacts");

  callButton.handlers.click();
  assert.equal($("phone").value, "+12025551234");
  assert.match($("selected-contact").textContent, /^Calling /);

  $("instructions").value = "Confirm my appointment";
  await $("dial").handlers.submit({preventDefault() {}});
  const call = requests.find(([path]) => path === "/calls");
  assert.deepEqual(JSON.parse(call[1].body), {
    phone_number: "+12025551234",
    instructions: "Confirm my appointment",
    user_info: {contact_name: contacts[0].name, contact_notes: "Ask for Dr. Lee"},
  });

  // Editing the number by hand drops the selection.
  $("phone").value = "+12025559999";
  $("phone").handlers.input();
  assert.equal($("selected-contact").textContent, "");
});

test("adds and deletes contacts through the API", async () => {
  const requests = [];
  let list = [];
  const fetch = async (path, options = {}) => {
    requests.push([path, options.method ?? "GET", options.body]);
    if (path === "/contacts" && options.method === "POST") {
      list = [{id: "n1", ...JSON.parse(options.body)}];
      return Response.json(list[0], {status: 201});
    }
    if (path === "/contacts/n1" && options.method === "DELETE") { list = []; return Response.json({}); }
    if (path === "/contacts") return Response.json({contacts: list});
    throw new Error("unexpected " + path);
  };
  const nodes = new Map();
  function element() {
    return {
      value: "", nodes: [], handlers: {},
      addEventListener(name, handler) { this.handlers[name] = handler; },
      append(...n) { this.nodes.push(...n); },
      replaceChildren(...n) { this.nodes = n; },
      hasAttribute(name) { return Object.hasOwn(this, name); },
      removeAttribute(name) { delete this[name]; },
    };
  }
  const $ = (id) => { if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id); };
  runInNewContext(source, {
    fetch, AbortController, TextDecoderStream, URL, URLSearchParams, encodeURIComponent,
    document: {getElementById: $, createElement: element, createTextNode: (text) => text},
    window: {addEventListener() {}, confirm: () => true},
  });

  $("key").value = "secret";
  $("contact-name").value = " Vet ";
  $("contact-phone").value = "+12025551234";
  await $("add-contact").handlers.submit({preventDefault() {}});
  assert.deepEqual(requests[0], ["/contacts", "POST", JSON.stringify({name: "Vet", phone: "+12025551234", notes: ""})]);
  assert.equal($("contact-name").value, "");
  assert.equal($("contact-list").nodes.length, 1);

  const deleteButton = $("contact-list").nodes[0].nodes[2];
  await deleteButton.handlers.click();
  assert.ok(requests.some(([p, m]) => p === "/contacts/n1" && m === "DELETE"));
  assert.equal($("contact-list").nodes.length, 0);
  assert.equal($("contacts-status").textContent, "No contacts yet.");
});

function layoutBrowser({storage} = {}) {
  const requests = [];
  const nodes = new Map();
  function element() {
    return {
      value: "", nodes: [], handlers: {}, attrs: {}, hidden: false,
      addEventListener(name, handler) { this.handlers[name] = handler; },
      append(...n) { this.nodes.push(...n); },
      replaceChildren(...n) { this.nodes = n; },
      setAttribute(name, value) { this.attrs[name] = value; },
      hasAttribute(name) { return Object.hasOwn(this, name); },
      removeAttribute(name) { delete this[name]; },
    };
  }
  const $ = (id) => { if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id); };
  const window = {addEventListener() {}, confirm: () => true};
  if (storage) window.localStorage = storage;
  runInNewContext(source, {
    fetch: async (path) => { requests.push(path); return new Promise(() => {}); },
    AbortController, TextDecoderStream, URL, URLSearchParams, encodeURIComponent,
    document: {getElementById: $, createElement: element, createTextNode: (t) => t},
    window,
  });
  return {$, requests};
}

test("the arrow collapses and expands the contacts pane and remembers the choice", () => {
  const saved = new Map();
  const storage = {getItem: (k) => saved.get(k) ?? null, setItem: (k, v) => saved.set(k, v)};
  const {$} = layoutBrowser({storage});
  assert.equal($("contacts-body").hidden, false);

  $("toggle-contacts").handlers.click();
  assert.equal($("contacts-body").hidden, true);
  assert.equal($("toggle-contacts").attrs["aria-expanded"], "false");
  assert.equal($("toggle-contacts").attrs["aria-label"], "Expand contacts");
  assert.equal(saved.get("contactsCollapsed"), "1");

  $("toggle-contacts").handlers.click();
  assert.equal($("contacts-body").hidden, false);
  assert.equal($("toggle-contacts").attrs["aria-expanded"], "true");
  assert.equal(saved.get("contactsCollapsed"), "0");

  // A new page load starts collapsed when that was the last choice.
  saved.set("contactsCollapsed", "1");
  const reloaded = layoutBrowser({storage});
  assert.equal(reloaded.$("contacts-body").hidden, true);
});

test("the toggle still works when storage is unavailable", () => {
  const storage = {getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); }};
  const {$} = layoutBrowser({storage});
  $("toggle-contacts").handlers.click();
  assert.equal($("contacts-body").hidden, true);
});

test("starting a call without an API key explains where to enter it", async () => {
  const {$, requests} = layoutBrowser();
  $("phone").value = "+12025551234";
  $("instructions").value = "hello";
  await $("dial").handlers.submit({preventDefault() {}});
  assert.equal($("error").textContent, "Enter your API key at the top first.");
  assert.deepEqual(requests, []);
});

function configBrowser(fetchImpl) {
  const nodes = new Map();
  function element() {
    return {
      value: "", nodes: [], handlers: {}, attrs: {}, hidden: false,
      addEventListener(name, handler) { this.handlers[name] = handler; },
      append(...n) { this.nodes.push(...n); },
      replaceChildren(...n) { this.nodes = n; },
      setAttribute(name, value) { this.attrs[name] = value; },
      hasAttribute(name) { return Object.hasOwn(this, name); },
      removeAttribute(name) { delete this[name]; },
    };
  }
  const $ = (id) => { if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id); };
  runInNewContext(source, {
    fetch: fetchImpl, AbortController, TextDecoderStream, URL, URLSearchParams, encodeURIComponent,
    document: {getElementById: $, createElement: element, createTextNode: (t) => t},
    window: {addEventListener() {}, confirm: () => true},
  });
  return $;
}

test("entering the API key shows the LLM and reasoning effort in Call controls", async () => {
  const calls = [];
  const $ = configBrowser(async (path, options) => {
    calls.push([path, options.headers["X-API-Key"]]);
    return Response.json({livekit_url: "wss://x", llm_model: "gpt-5.4", reasoning_effort: "none"});
  });
  $("key").value = "secret";
  await $("key").handlers.change();
  assert.deepEqual(calls, [["/console-config", "secret"]]);
  assert.equal($("llm-model").textContent, "gpt-5.4");
  assert.equal($("reasoning-effort").textContent, "none");

  // Same key again: no extra request.
  await $("key").handlers.change();
  assert.equal(calls.length, 1);
});

test("a rejected API key is reported in the model settings", async () => {
  const $ = configBrowser(async () => new Response("", {status: 401}));
  $("key").value = "wrong";
  await $("key").handlers.change();
  assert.equal($("llm-model").textContent, "API key not accepted");
  assert.equal($("reasoning-effort").textContent, "–");
});

test("starting a call refreshes the model settings from the same config request", async () => {
  const $ = configBrowser(async (path) => {
    if (path === "/console-config") {
      return Response.json({livekit_url: "wss://x", llm_model: "gpt-4o", reasoning_effort: "default"});
    }
    if (path === "/calls") return Response.json({task_id: "call-1", livekit_token: "t"});
    return new Promise(() => {});
  });
  $("key").value = "secret";
  $("phone").value = "+12025551234";
  $("instructions").value = "hi";
  await $("dial").handlers.submit({preventDefault() {}});
  assert.equal($("llm-model").textContent, "gpt-4o");
  assert.equal($("reasoning-effort").textContent, "default");
});
