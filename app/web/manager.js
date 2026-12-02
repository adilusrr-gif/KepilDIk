"use strict";

function initializeRoomChat() {
  const endpoint = apiPath + "/manager";
  const panel = $("bot-panel");
  const chatView = $("bot-chat-view");
  const chatIsOpen = () => panel.open && !chatView.hidden;
  const question = $("manager-question");
  const useAI = $("manager-use-ai");
  const history = $("manager-history");
  const form = $("manager-form");
  const status = $("manager-status");
  const prompts = [
    ["Сумма договора", "Какие суммы предложили заказчик и исполнитель? Какую сумму они уже подтвердили?"],
    ["Критерии приёмки", "Какие критерии приёмки указаны для каждой работы в этом договоре?"],
    ["Следующий шаг", "Какой мой следующий шаг по договору?"],
    ["Спорные пункты", "Какие расхождения в предложениях нужно согласовать?"],
    ["Формулировка", "Предложи формулировку для согласования спорного пункта."],
  ];
  let snapshot = null;
  let preferLocalAI = true;
  let lastMessages = "";
  let reading = false;
  let posting = false;
  let sequence = 0;
  let lastAttempt = null;
  let transportError = false;
  let roomChanged = false;
  let firstOpen = true;

  function fitQuestion() {
    if (!question.clientWidth) return;
    question.style.height = "auto";
    question.style.height = Math.min(120, question.scrollHeight) + "px";
  }

  for (const [label, text] of prompts) {
    const button = el("button", label);
    button.type = "button";
    button.addEventListener("click", () => {
      question.value = text;
      question.dispatchEvent(new Event("input"));
      question.focus();
    });
    $("manager-prompts").append(button);
  }

  function updateControls() {
    const provider = snapshot?.provider;
    const available = Boolean(provider?.available);
    if (!available) useAI.checked = false;
    $("manager-ai-option").hidden = !available;
    $("manager-provider-label").textContent = provider?.local
      ? "Локальный ИИ · " + provider.label
      : "Спросить " + (provider?.label || "облачный ИИ");
    let disclosure = "Ответ по правилам текущей редакции договора.";
    if (useAI.checked) {
      disclosure = provider.local
        ? "Модель на сервере KepilDik ответит по условиям текущей редакции этого договора с учётом недавней переписки с ней."
        : "После отправки " + provider.label + " получит ваш вопрос, условия текущей редакции этого договора и недавние сообщения этой редакции, отправленные этому сервису.";
    } else if (!available && provider?.reason) {
      disclosure += " " + provider.reason;
    }
    $("manager-disclosure").textContent = disclosure;
    $("manager-active-mode").textContent = useAI.checked ? provider.label : "По правилам";
    const state = posting ? "busy" : transportError ? "offline" : snapshot ? "ready" : "loading";
    if (status.dataset.state !== state) {
      status.dataset.state = state;
      status.textContent = {busy: "Готовим ответ…", offline: "Нет связи", ready: "На связи", loading: "Подключаемся…"}[state];
    }
    $("manager-send").disabled = posting || !question.value.trim();
    form.setAttribute("aria-busy", String(posting));
    question.readOnly = posting;
    useAI.disabled = posting;
    $("manager-prompts").inert = posting;
    $("manager-fallback").disabled = posting;
  }

  function renderHistory(data) {
    // A periodic refresh of an unchanged conversation must preserve selection and scroll.
    const key = JSON.stringify([data.version, data.messages]);
    if (key === lastMessages) return;
    lastMessages = key;
    const atEnd = history.scrollHeight - history.clientHeight - history.scrollTop < 12;
    const entries = data.messages.map(message => {
      const item = el("li", null, "manager-entry");
      const author = titleByRole[message.role];
      const isMine = message.role === data.role;
      const older = message.version !== data.version;
      let source = "Ответ по правилам";
      if (message.mode === "ai") source = message.provider === "ollama" ? "Ответ локального ИИ" : "Ответ ИИ";
      const request = el("div", null, "manager-question-bubble" + (isMine ? " mine" : ""));
      request.append(el("span", author + (isMine ? " (вы)" : "") + " · редакция " +
        message.version + (older ? " · прежние условия" : ""), older ? "meta outdated" : "meta"),
        el("p", message.question));
      const response = el("div", null, "manager-answer-bubble");
      response.append(el("span", source, "meta"), el("p", message.answer, "reply"));
      item.append(request, response);
      return item;
    });
    history.replaceChildren(...entries);
    history.hidden = entries.length === 0;
    $("manager-empty").hidden = entries.length > 0;
    if (atEnd && chatIsOpen()) history.scrollTop = history.scrollHeight;
  }

  function render(data) {
    const provider = data.provider;
    if (provider?.available && provider.local) {
      useAI.checked = preferLocalAI;
    } else if (snapshot?.provider?.id !== provider?.id || snapshot?.provider?.label !== provider?.label) {
      useAI.checked = false;
    }
    snapshot = data;
    $("manager-summary").textContent = data.guide.summary;
    $("manager-role-guide").textContent = data.role === "customer"
      ? "Следующий шаг заказчика" : "Следующий шаг исполнителя";
    $("manager-steps").replaceChildren(...data.guide.steps.map(step => el("li", step)));
    $("manager-revision").textContent = "Редакция " + data.version;
    renderHistory(data);
    updateControls();
  }

  async function reload() {
    if (posting || reading) return;
    const ticket = ++sequence;
    reading = true;
    roomChanged = false;
    try {
      const data = await api(endpoint);
      if (ticket !== sequence) return;
      if (transportError) {
        if (!lastAttempt) note("manager-note", "");
        transportError = false;
      }
      render(data);
    } catch (error) {
      if (ticket !== sequence) return;
      transportError = true;
      if (!snapshot) $("manager-summary").textContent = "Не удалось загрузить подсказку";
      note("manager-note", error.message, true);
      updateControls();
    } finally {
      if (ticket === sequence) {
        reading = false;
        if (roomChanged) reload();
      }
    }
  }

  function requestId() {
    return Array.from(crypto.getRandomValues(new Uint8Array(16)),
      byte => byte.toString(16).padStart(2, "0")).join("");
  }

  async function send() {
    const text = question.value.trim();
    if (posting || !text) return;
    const command = new CustomEvent("assistant-command", {detail: {text}, cancelable: true});
    if (!document.dispatchEvent(command)) {
      if (!command.detail.keepText) {
        question.value = "";
        question.dispatchEvent(new Event("input"));
      }
      return;
    }
    if (!snapshot) {
      note("manager-note", "Дождитесь загрузки договора и отправьте вопрос ещё раз.", true);
      reload();
      return;
    }
    const input = {version: snapshot.version, question: text, use_ai: useAI.checked};
    if (input.use_ai) input.provider = snapshot.provider.id;
    const signature = JSON.stringify(input);
    if (!lastAttempt || lastAttempt.signature !== signature) {
      lastAttempt = {signature, id: requestId()};
    }
    posting = true;
    ++sequence;
    reading = false;
    $("manager-fallback").hidden = true;
    note("manager-note", "");
    transportError = false;
    updateControls();
    let refreshNeeded = false;
    try {
      const data = await api(endpoint, "POST", {...input, request_id: lastAttempt.id});
      question.value = "";
      fitQuestion();
      lastAttempt = null;
      render(data);
      history.scrollTop = history.scrollHeight;
      note("manager-note", "Ответ добавлен в общую историю.");
    } catch (error) {
      if (!error.status) transportError = true;
      if (error.status === 409) {
        refreshNeeded = true;
        note("manager-note", error.message + " Вопрос сохранён в поле. Сверьте редакцию перед повторной отправкой.", true);
      } else {
        $("manager-fallback").hidden = !(error.status === 503 && input.use_ai);
        note("manager-note", error.message + " Ваш вопрос остался в поле ввода.", true);
      }
    } finally {
      posting = false;
      updateControls();
      if (refreshNeeded || roomChanged) await reload();
    }
  }

  question.addEventListener("input", () => {
    fitQuestion();
    $("manager-fallback").hidden = true;
    updateControls();
  });
  question.addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (!event.repeat) form.requestSubmit();
  });
  useAI.addEventListener("change", () => {
    if (snapshot?.provider?.local) preferLocalAI = useAI.checked;
    $("manager-fallback").hidden = true;
    updateControls();
  });
  $("manager-fallback").addEventListener("click", () => {
    useAI.checked = false;
    if (snapshot?.provider?.local) preferLocalAI = false;
    send();
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    send();
  });
  document.addEventListener("bot-chat-opened", () => {
    fitQuestion();
    if (firstOpen) {
      history.scrollTop = history.scrollHeight;
      firstOpen = false;
    }
    reload();
  });
  window.addEventListener("resize", fitQuestion);
  document.addEventListener("room-state-changed", () => {
    roomChanged = true;
    reload();
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) reload(); });
  setInterval(() => { if (chatIsOpen() && !document.hidden) reload(); }, 3000);
  reload();
}

if (isRoom) {
  if ($("bot-chat-view")) initializeRoomChat();
  else document.addEventListener("bot-chat-ready", initializeRoomChat, {once:true});
}
