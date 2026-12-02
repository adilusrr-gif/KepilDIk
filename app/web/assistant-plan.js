"use strict";

document.addEventListener("bot-chat-ready", () => {
  const launch = document.getElementById("assistant-plan");
  const box = document.getElementById("assistant-plan-result");
  if (!launch || !box) return;
  const question = document.getElementById("manager-question");
  box.innerHTML = `
    <form class="kb-plan-form">
      <label for="assistant-goal">Какую задачу хотите решить?</label>
      <textarea id="assistant-goal" maxlength="1200" rows="2" required></textarea>
      <p class="kb-plan-disclosure"></p>
      <div><button type="submit">Подобрать с ИИ</button> <button type="button" class="kb-plan-cancel">Закрыть</button></div>
    </form>
    <p class="kb-plan-status" role="status"></p>
    <button type="button" class="kb-plan-run" hidden>Открыть инструмент</button>`;
  const form = box.querySelector("form");
  const goal = box.querySelector("textarea");
  const submit = box.querySelector('[type="submit"]');
  const disclosure = box.querySelector(".kb-plan-disclosure");
  const status = box.querySelector(".kb-plan-status");
  const run = box.querySelector(".kb-plan-run");
  let provider, attempt, result;
  let loadingProvider = 0;
  let working = false;

  function update() {
    submit.disabled = working || !provider?.available || !state || goal.value.trim().length < 3;
    goal.readOnly = working;
    if (result && result.version !== state?.version) {
      result = null;
      run.hidden = true;
      status.textContent = "Редакция изменилась. Подберите действие для текущих условий.";
    }
  }

  async function show() {
    const description = question.value.trim();
    if (description && description !== goal.value.trim() && !question.readOnly && !working) {
      if (!goal.value.trim() || result || window.confirm("Заменить описание предыдущей личной задачи новым текстом?")) {
        goal.value = question.value;
        goal.dispatchEvent(new Event("input"));
        question.value = "";
        question.dispatchEvent(new Event("input"));
      }
    }
    if (!box.hidden) { goal.focus(); return; }
    box.hidden = false;
    launch.setAttribute("aria-expanded", "true");
    provider = null;
    disclosure.textContent = "Проверяем доступность модели…";
    goal.focus();
    update();
    const seq = ++loadingProvider;
    try {
      const data = await api(apiPath + "/workflow/plan-provider");
      if (seq !== loadingProvider) return;
      provider = data;
      disclosure.textContent = data.available
        ? "По кнопке «Подобрать с ИИ» " + data.label + " получит описание задачи, вашу роль и статус допуска и подтверждения. Рекомендацию увидите только вы."
        : (data.reason || "Модель недоступна.") + " Доступные действия можно выбрать в меню помощника.";
    } catch (error) {
      if (seq === loadingProvider) disclosure.textContent = error.message;
    }
    update();
  }
  launch.setAttribute("aria-controls", box.id);
  launch.setAttribute("aria-expanded", "false");
  launch.addEventListener("click", show);
  // Exact commands run first. A request for help doing something opens a private
  // preview, where the participant chooses whether to send the goal to the model.
  document.addEventListener("assistant-command", event => {
    if (event.defaultPrevented || typeof event.detail?.text !== "string") return;
    const text = event.detail.text.trim().toLowerCase().replaceAll("ё", "е");
    const task = /^(?:помоги(?:те)?(?: мне)?|хочу|мне (?:надо|нужно)|как (?:мне |нам )?)(?:\s*)(?:заполнить|подготовить|составить|оформить|подать|проверить|сравнить|согласовать|подписать|выгрузить|загрузить|прикрепить|распознать|отсканировать|перенести|поставить)(?:\s|[?!.]|$)/u;
    if (!task.test(text)) return;
    event.preventDefault();
    event.detail.keepText = true;
    void show();
  });
  box.querySelector(".kb-plan-cancel").onclick = () => {
    ++loadingProvider;
    box.hidden = true;
    launch.setAttribute("aria-expanded", "false");
    launch.focus();
  };
  goal.addEventListener("input", () => {
    result = null;
    run.hidden = true;
    status.textContent = "";
    update();
  });
  document.addEventListener("room-state-changed", update);
  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const fields = {goal: goal.value.trim(), version: state.version, provider: provider.id};
    const signature = JSON.stringify(fields);
    if (attempt?.signature !== signature) {
      attempt = {signature, id: Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, "0")).join("")};
    }
    working = true;
    run.hidden = true;
    result = null;
    status.textContent = "Подбираем инструмент…";
    update();
    try {
      result = await api(apiPath + "/workflow/plan", "POST", {...fields, request_id: attempt.id});
      status.textContent = result.action === "clarify"
        ? "Уточните, с чем нужна помощь. Например, опишите документ или этап согласования."
        : result.description;
      run.hidden = result.action === "clarify";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      working = false;
      update();
    }
  };
  run.onclick = () => {
    if (!result || result.version !== state?.version || run.hidden) { update(); return; }
    const action = result.action;
    box.hidden = true;
    launch.setAttribute("aria-expanded", "false");
    document.dispatchEvent(new CustomEvent("assistant-run-tool", {detail: {action}}));
  };
});
