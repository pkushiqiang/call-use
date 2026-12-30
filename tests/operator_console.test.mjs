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
