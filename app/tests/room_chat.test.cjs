const {test} = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {webcrypto} = require("node:crypto");

class Control extends EventTarget {
  constructor() {
    super();
    this.checked = false;
    this.value = "";
    this.children = [];
    this.dataset = {};
    this.attributes = new Map();
  }

  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute(name, value) { this.attributes.set(name, value); }
}

test("room assistant keeps local choice across refreshes, preserves a failed question and requires cloud opt-in", async () => {
  const controls = new Map();
  function control(id) {
    if (!controls.has(id)) controls.set(id, new Control());
    return controls.get(id);
  }
  const document = new EventTarget();
  const local = {available: true, id: "ollama", local: true, label: "Qwen2.5 7B"};
  const room = {provider: local, guide: {summary: "", steps: []}, version: 3, role: "customer", messages: []};
  const submissions = [];
  async function api(endpoint, method, body) {
    assert.equal(endpoint, "/api/room/test/manager");
    if (method === "POST") {
      submissions.push(body);
      throw Object.assign(new Error("Модель недоступна"), {status: 503});
    }
    return {...room};
  }

  const source = readFileSync(path.join(__dirname, "../web/manager.js"), "utf8");
  vm.runInNewContext(source, {isRoom: true, apiPath: "/api/room/test", api, $: control,
    el: () => new Control(), document, window: new EventTarget(), CustomEvent, Event,
    setInterval() {}, note() {}, crypto: webcrypto});
  const flush = () => new Promise(resolve => setImmediate(resolve));
  async function refresh() {
    document.dispatchEvent(new Event("room-state-changed"));
    await flush();
  }
  await flush();
  const useAI = control("manager-use-ai");
  assert.equal(useAI.checked, true);
  assert.match(control("manager-disclosure").textContent, /текущей редакции этого договора/);
  const question = control("manager-question");
  question.value = "О какой ставке договорились?";
  for (let i = 0; i < 2; i++) {
    control("manager-form").dispatchEvent(new Event("submit", {cancelable: true}));
    await flush();
    assert.equal(question.value, "О какой ставке договорились?");
    assert.equal(control("manager-fallback").hidden, false);
  }
  assert.equal(submissions[0].provider, "ollama");
  assert.equal(submissions[0].version, 3);
  assert.equal(submissions[0].request_id, submissions[1].request_id);
  useAI.checked = false;
  useAI.dispatchEvent(new Event("change"));
  await refresh();
  assert.equal(useAI.checked, false);

  useAI.checked = true;
  useAI.dispatchEvent(new Event("change"));
  room.provider = {available: true, id: "openai", label: "OpenAI"};
  await refresh();
  assert.equal(useAI.checked, false);
  useAI.checked = true;
  useAI.dispatchEvent(new Event("change"));
  await refresh();
  assert.equal(useAI.checked, true);
  assert.match(control("manager-disclosure").textContent, /OpenAI получит ваш вопрос/);
});
