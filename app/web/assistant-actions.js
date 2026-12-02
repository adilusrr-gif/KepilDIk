"use strict";
(() => {
  const byId = id => document.getElementById(id);
  const send = (type, detail) => document.dispatchEvent(new CustomEvent(type, {detail}));
  const room = () => typeof state !== "undefined" && ["customer", "contractor"].includes(state?.role) ? state : null;
  const stages = {
    offer: "Подготовить предмет и смету", scan: "Загрузить и распознать документ",
    apply: "Подать заявку на допуск", review: "Рассмотреть заявку исполнителя",
    party: "Заполнить сведения своей стороны", compare: "Сравнить предложения",
    approve: "Подтвердить редакцию", pdf: "Получить PDF с QR", sign: "Подписать договор ЭЦП",
    reminder: "Назначить личный срок"
  };
  let mount, selector, content, active = "", editor = null;

  function node(type, text, className) {
    const n = document.createElement(type);
    if (text) n.textContent = text;
    if (className) n.className = className;
    return n;
  }
  function button(label, onClick) {
    const b = node("button", label);
    b.type = "button"; b.addEventListener("click", onClick);
    return b;
  }
  function focusControl(id) {
    const control = byId(id);
    if (!control || control.disabled || control.closest("[hidden], [inert]")) {
      byId("assistant-action-note").textContent = "Действие пока недоступно. Проверьте текущий этап комнаты.";
      return false;
    }
    send("assistant-focus-control", {control});
    return true;
  }
  function instruction(message, actions = []) {
    content.replaceChildren(node("p", message));
    for (const [label, id] of actions) {
      content.append(button(label, () => {
        if (!focusControl(id)) renderStep();
      }));
    }
  }

  function startEditor(initial) {
    const original = readForm();
    const draft = initial || original;
    const base = {version:room().version, role:room().role, original:JSON.stringify(original)};
    const wrap = node("div", "", "as-offer");
    const form = node("form");
    const intro = node("p", initial
      ? "Условия второй стороны скопированы в личный черновик. При переносе они заменят поля вашего рабочего предложения."
      : "Проверьте свои условия. Вторая сторона увидит их после сохранения предложения в комнате.");
    const lines = node("div", "", "as-lines");
    const preview = node("div", "", "as-preview");
    const notice = node("p", "", "as-notice");
    notice.setAttribute("role","status");
    const fields = [];

    function field(label, key, value, max, numberMin) {
      const holder = node("label", label);
      const area = key === "subject" || key === "acceptance";
      const input = node(area ? "textarea" : "input");
      input.name = key; input.required = true;
      if (area) input.rows = 2;
      if (numberMin === undefined) input.maxLength = max;
      else {
        input.type = "number"; input.min = numberMin; input.max = max; input.step = "1";
      }
      input.value = value ?? ""; holder.append(input);
      return {holder, input};
    }
    const subject = field("Предмет договора", "subject", draft.subject, 2000);
    function addLine(item, open) {
      const box = node("details");
      box.open = open;
      const headline = node("summary");
      const grid = node("div", "", "as-fields");
      const refs = {};
      for (const [caption, key, limit, min] of [
        ["Работа", "name", 300], ["Количество", "quantity", 1000000, 1],
        ["Единица", "unit", 80], ["Ставка, ₸", "rate", 1000000000, 0],
        ["Критерий приёмки", "acceptance", 2000]
      ]) {
        const f = field(caption, key, item[key], limit, min);
        refs[key] = f.input; grid.append(f.holder);
      }
      refs.name.addEventListener("input", numberRows);
      fields.push(refs);
      box.append(headline, grid, button("Убрать работу", () => {
        if (fields.length === 1) { notice.textContent = "Для сметы нужна хотя бы одна работа."; return; }
        fields.splice(fields.indexOf(refs), 1); box.remove(); changed(); numberRows(); add.disabled = false;
      }));
      lines.append(box); numberRows();
    }
    function numberRows() {
      [...lines.children].forEach((box, i) => {
        const title = fields[i].name.value.trim();
        box.querySelector("summary").textContent = "Работа " + (i + 1) + (title ? " · " + title : "");
      });
    }
    for (const item of draft.items) addLine(item, fields.length === 0);
    if (!fields.length) addLine({}, true);
    function changed() { preview.replaceChildren(); preview.hidden = true; notice.textContent = ""; }
    function current() {
      return room()?.version === base.version && room()?.role === base.role && !blocked &&
        baseVersion === base.version && JSON.stringify(readForm()) === base.original;
    }
    function check() {
      if (!current()) {
        recovery.hidden = false;
        notice.textContent = "В комнате изменилась редакция или рабочая форма. Ваш ввод здесь сохранён. Сверьте изменения, прежде чем начать новый черновик.";
        return false;
      }
      if (busy) { notice.textContent = "Подождите, пока завершится операция в комнате."; return false; }
      return true;
    }
    const add = button("Добавить работу", () => {
      if (fields.length >= 100) return;
      addLine({}, true); changed(); add.disabled = fields.length >= 100;
      fields.at(-1).name.focus();
    });
    add.disabled = fields.length >= 100;
    const inspect = node("button", "Предпросмотр сметы");
    inspect.type = "submit";
    form.append(subject.holder, lines, add, inspect);
    form.addEventListener("input", changed);
    // Reveal a collapsed row before the browser moves focus to an invalid input.
    form.addEventListener("invalid", e => {
      const row = e.target.closest("details");
      if (row) row.open = true;
    }, true);
    form.addEventListener("submit", e => {
      e.preventDefault();
      if (!check()) return;
      const offer = {subject:subject.input.value.trim(), currency:"KZT", items:[]};
      let total = 0n;
      const list = node("ul");
      for (const refs of fields) {
        const item = {};
        for (const [key, input] of Object.entries(refs)) {
          item[key] = input.type === "number" ? input.valueAsNumber : input.value.trim();
          if (item[key] === "") {
            refs.name.closest("details").open = true; input.focus();
            notice.textContent = "Заполните все поля работы содержательным текстом."; return;
          }
        }
        const amount = BigInt(item.quantity) * BigInt(item.rate);
        total += amount; offer.items.push(item);
        list.append(node("li", item.name + " · " + item.quantity + " " + item.unit + " × " + money(item.rate) + " = " + money(amount) + ". Приёмка — " + item.acceptance));
      }
      if (!offer.subject) { subject.input.focus(); notice.textContent = "Укажите предмет договора."; return; }
      const transfer = button("Перенести в мою форму", () => {
        if (!check()) return;
        writeForm(offer); flagDirty();
        editor = null; show("");
        focusControl("save");
      });
      preview.hidden = false;
      preview.replaceChildren(node("h4", "Редакция " + base.version + " · " + money(total)),
        node("p", offer.subject), list, transfer);
      notice.textContent = "Сверьте суммы и критерии перед переносом.";
    });
    const recovery = node("div", "", "as-recovery");
    recovery.append(button("Сверить с рабочей формой", () => focusControl(blocked ? "rebase" : "subject")),
      button("Заменить черновик текущей формой", () => {
        if (blocked) { focusControl("rebase"); return; }
        if (!busy && room() && window.confirm("Заменить введённые здесь данные текущими полями вашей рабочей формы?")) {
          editor = null; renderStep();
        }
      }));
    function update() {
      recovery.hidden = current();
      if (!recovery.hidden) check();
    }
    preview.hidden = true;
    wrap.append(intro, form, preview, notice, recovery);
    return {wrap, update};
  }

  function renderStep() {
    const s = room();
    if (!content || !s) return;
    content.hidden = !active;
    if (!active) { content.replaceChildren(); return; }
    if (active === "offer") {
      if (!editor) editor = startEditor();
      if (content.firstChild !== editor.wrap) content.replaceChildren(editor.wrap);
      editor.update(); return;
    }
    const q = s.qualification?.status;
    const own = s.role === "customer" ? "заказчика" : "исполнителя";
    switch (active) {
      case "apply":
        if (s.role !== "contractor") return instruction("Заявку подаёт исполнитель. Вы можете рассмотреть поступившую заявку.");
        return instruction((q === "submitted" ? "Ваша заявка находится у заказчика на проверке. " :
          q === "approved" ? "Ваш допуск одобрен. " : q === "changes_requested" ? "Заказчик запросил уточнение. " : "") +
          "Проверьте специальность и подтверждение опыта, при необходимости приложите PDF или PNG до 1 МиБ. Отправьте заполненную заявку заказчику.",
          [["Открыть мою заявку", "q-specialty"]]);
      case "review":
        if (s.role !== "customer") return instruction("Заявку рассматривает заказчик. Статус своего допуска можно проверить в комнате.");
        if (q !== "submitted") return instruction(q === "approved" ? "Вы уже одобрили допуск исполнителя." :
          q === "changes_requested" ? "Вы запросили уточнение. Ожидается обновлённая заявка." : "Исполнитель ещё не подал заявку.");
        return instruction("Сверьте специальность и подтверждение опыта. В разделе допуска вы можете одобрить заявку или написать, что нужно уточнить.",
          [["Рассмотреть заявку", "q-comment"]]);
      case "party":
        return instruction("Заполните наименование " + own + ", ФИО подписанта и основание полномочий. Перед сохранением проверьте написание по документам.",
          [["Открыть мои реквизиты", "party-name"]]);
      case "compare": {
        const other = s[s.role === "customer" ? "contractor" : "customer"];
        if (!hasContent(other)) return instruction("Вторая сторона ещё не заполнила своё предложение. Вы можете подготовить своё.", [["Открыть своё предложение", "subject"]]);
        const issues = s.draft?.issues || [];
        instruction(issues.length ? "Проверьте расхождения по текущей редакции." : "Расхождений в текущей редакции нет.");
        const list = node("ul");
        for (const issue of issues) list.append(node("li", issue));
        content.append(list);
        for (const role of ["customer", "contractor"]) {
          const offer = s[role];
          const details = node("details");
          const rows = node("ul");
          for (const item of offer.items) {
            rows.append(node("li", (item.name || "Работа") + " · " + (item.quantity ?? "—") + " " +
              item.unit + " × " + (item.rate == null ? "ставка не указана" : money(item.rate)) +
              ". Приёмка — " + (item.acceptance || "не указана") + "."));
          }
          details.append(node("summary", role === "customer" ? "Условия заказчика" : "Условия исполнителя"),
            node("p", offer.subject || "Предмет не указан."), rows);
          content.append(details);
        }
        content.append(button("Взять условия второй стороны в черновик", () => {
          if (blocked || busy || s.version !== room()?.version) { renderStep(); return; }
          if (editor && !window.confirm("Заменить личный черновик условиями второй стороны?")) return;
          editor = startEditor(other); show("offer");
        }), button("Открыть своё предложение", () => focusControl("subject")));
        return;
      }
      case "approve":
        if (s.approvals[s.role]) return instruction("Ваше подтверждение редакции " + s.version + " уже записано.");
        if (q !== "approved") return instruction("Для подтверждения условий сначала нужен одобренный допуск исполнителя.");
        if (dirty || blocked) return instruction("Сначала проверьте свои несохранённые изменения.", [["Открыть рабочую форму", blocked ? "rebase" : "subject"]]);
        if (s.draft?.issues?.length) return instruction("Для подтверждения сторонам нужно согласовать расхождения в предложениях.", [["Открыть своё предложение", "subject"]]);
        return instruction("Редакция " + s.version + ". Сумма — " + money(s.draft.amount) + ". После проверки подтвердите условия своей стороны в комнате.",
          [["Перейти к подтверждению", "approve"]]);
      case "pdf":
      case "sign": {
        if (s.status !== "agreed") return instruction("Выпустить PDF с QR и подписать его можно после подтверждения одной редакции обеими сторонами.");
        if (byId("workflow-documents")?.dataset.version !== String(s.version)) return instruction("Загружаются документы редакции " + s.version + "…");
        if (byId("document-issue")) return instruction("Выпустите оригинал PDF редакции " + s.version + ". QR откроет страницу проверки документа.",
          [["Перейти к выпуску PDF", "document-issue"]]);
        if (!byId("document-pdf")) return instruction("Загружается оригинал PDF…");
        if (active === "pdf") return instruction("Оригинал PDF и страница проверки готовы для редакции " + s.version + ".",
          [["Открыть раздел с оригиналом", "document-pdf"], ["Перейти к ссылке проверки QR", "document-qr"]]);
        return instruction(byId("document-sign") ? "Проверьте оригинал PDF. В разделе подписания выберите собственную ЭЦП в NCALayer или загрузите готовый CMS." :
          "Ваша подпись подтверждена для этой редакции. Результат проверки доступен по QR.",
          [["Перейти к " + (byId("document-sign") ? "подписанию" : "проверке"), byId("document-sign") ? "document-sign" : "document-qr"]]);
      }
    }
  }
  function show(id, source, focusStep = false) {
    byId("assistant-action-note").textContent = "";
    if (id === "scan" || id === "reminder") {
      active = ""; selector.value = ""; renderStep();
      const transfer = source ? {source, accepted:false} : undefined;
      send(id === "scan" ? "assistant-show-scan" : "assistant-open-reminders", transfer);
      return !transfer || transfer.accepted;
    }
    active = id; selector.value = id; renderStep();
    if (id && focusStep) {
      content.focus({preventScroll:true});
      content.scrollIntoView({block:"start"});
    }
  }

  // Match complete action requests. Questions and references to actions inside prose remain chat messages.
  const commands = [
    ["scan", /^(?:загрузи(?:ть)?|загрузите|(?:от)?сканируй(?:те)?|(?:от)?сканировать|распознай(?:те)?|распознать|прикрепи(?:ть)?|прикрепите) (?:документ|скан|файл|фото)(?: для распознавания)?$/u],
    ["scan", /^(?:составь|составить|подготовь|подготовить) (?:предложение|договор|смету|проект договора) по (?:скану|документу)$/u],
    ["offer", /^(?:составь|составить|подготовь|подготовить|заполни(?:ть)?|заполните|укажи|указать) (?:предложение|договор|смету|предмет(?: договора)?|предмет и смету|объем и ставку|критерии приемки)$/u],
    ["apply", /^(?:подать|подай|оформить|оформи|отправить|отправь) заявку(?: на (?:допуск|аккредитацию))?$/u],
    ["review", /^(?:рассмотреть|рассмотри|проверь|проверить|одобрить|одобри|вернуть) (?:заявку(?: исполнителя)?|допуск исполнителя)$/u],
    ["party", /^(?:заполни(?:ть)?|добавь|добавить|указать|укажи) (?:мои )?(?:реквизиты|сведения (?:моей |своей )?стороны)$/u],
    ["compare", /^(?:сравни(?:ть)?|сопоставь|сопоставить|сверь|сверить) (?:предложения|условия|сметы)(?: сторон)?$/u],
    ["approve", /^(?:подтверди(?:ть)?|согласуй|согласовать) (?:редакцию|условия(?: договора)?)$/u],
    ["pdf", /^(?:выпусти(?:ть)?|выгрузить|выгрузи|скачай|скачать|получить|покажи|показать|открыть) (?:pdf(?: с qr(?:-кодом)?)?|qr(?:-код)?|договор в pdf)$/u],
    ["sign", /^(?:подпиши|подписать) (?:договор|pdf)(?: (?:с |через )?(?:эцп|ncalayer))?$/u],
    ["reminder", /^(?:назначь|назначить|поставь|поставить|установить|установи|добавить|добавь) (?:личный срок|срок(?: договора)?|напоминание)$/u]
  ];
  function init() {
    if (mount?.isConnected || !(mount = byId("assistant-actions-mount"))) return;
    mount.classList.add("as-tools");
    const label = node("label", "Действия с договором");
    selector = node("select"); selector.id = "assistant-stage"; selector.disabled = true;
    selector.addEventListener("change", () => show(selector.value));
    label.append(selector); content = node("div", "", "as-step"); content.hidden = true; content.tabIndex = -1;
    const actionNote = node("p", "", "as-notice");
    actionNote.id = "assistant-action-note"; actionNote.setAttribute("role", "status");
    mount.append(label, content, actionNote);
    update();
  }
  function update() {
    const s = room();
    if (!mount || !s) return;
    if (selector.dataset.role !== s.role) {
      editor = null; active = ""; selector.replaceChildren();
      selector.append(new Option("Выберите действие", ""));
      for (const [key, label] of Object.entries(stages)) {
        if ((key === "apply" && s.role !== "contractor") || (key === "review" && s.role !== "customer")) continue;
        selector.append(new Option(label, key));
      }
      selector.dataset.role = s.role; selector.disabled = false;
    }
    renderStep();
  }
  document.addEventListener("assistant-command", event => {
    const text = event.detail?.text;
    if (typeof text !== "string") return;
    const source = /^(?:пожалуйста,?\s+)?(?:составь|составить|подготовь|подготовить)\s+(?:проект договора|договор|смету|предложение)\s+по\s+описанию\s*:\s*([\s\S]+)$/iu.exec(text.trim());
    const command = text.trim().toLowerCase().replaceAll("ё","е").replace(/\s+/g," ")
      .replace(/^пожалуйста,?\s+|,?\s+пожалуйста[.!]?$/gu,"").replace(/[.!]+$/u,"");
    const stage = source ? "scan" : commands.find(([, pattern]) => pattern.test(command))?.[0];
    if (!stage) return;
    event.preventDefault();
    if (!mount || !room()) {
      event.detail.keepText = true;
      const note = byId("assistant-action-note") || byId("manager-note");
      if (note) note.textContent = "Данные комнаты ещё не загружены. Повторите команду после подключения.";
      return;
    }
    if (show(stage, source?.[1].trim(), true) === false) event.detail.keepText = true;
  });
  document.addEventListener("assistant-run-tool", event => {
    const action = event.detail?.action;
    if (!mount || !room() || !Object.hasOwn(stages, action)) return;
    show(action, undefined, true);
  });
  document.addEventListener("bot-chat-ready", init);
  document.addEventListener("room-state-changed", update);
  document.addEventListener("bot-chat-opened", renderStep);
  document.addEventListener("room-documents-rendered", () => {
    if (active === "pdf" || active === "sign") renderStep();
  });
  init();
})();
