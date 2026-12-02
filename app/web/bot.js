"use strict";

(() => {
  const id = (value) => document.getElementById(value);
  if (id("kepildik-bot")) return;

  const inRoom = /^\/room\/[A-Za-z0-9_-]{43}$/.test(location.pathname) && !!id("room");
  const atHome = location.pathname === "/" && !!id("home");
  const roomEndpoint = "/api" + location.pathname + "/reminder";
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  const dayFormatter = new Intl.DateTimeFormat("ru-RU", {
    day: "numeric", month: "long", year: "numeric", timeZone: "UTC",
  });
  const root = document.createElement("aside");
  root.id = "kepildik-bot";
  root.setAttribute("aria-label", "Помощник KepilDik");
  // Only the static interface is markup. Server values are always rendered as text.
  root.innerHTML = `
    <button id="bot-launcher" type="button" aria-label="Помощник KepilDik"
      aria-haspopup="dialog" aria-expanded="false" aria-controls="bot-panel">
      <span class="kb-avatar" aria-hidden="true">
        <video muted loop playsinline preload="none" poster="/media/kepildik-bot-poster.webp"></video>
      </span>
      <span class="kb-launch-label">Помощник</span>
      <span class="kb-count" hidden></span>
    </button>
    <div id="bot-notice" role="status"></div>
    <dialog id="bot-panel" aria-labelledby="bot-title">
      <div class="kb-header">
        <img class="kb-header-avatar" src="/media/kepildik-bot-poster.webp" alt="" width="46" height="46">
        <div><h2 id="bot-title">Помощник KepilDik</h2><p>Оформление и сроки договоров</p></div>
        <button id="bot-close" class="kb-icon" type="button" aria-label="Закрыть помощника" autofocus>×</button>
      </div>
      <div class="kb-body" id="bot-main-view">
        <section aria-labelledby="bot-action-title"><h3 id="bot-action-title">Помощь с договором</h3>
          <p id="bot-guidance" hidden></p>
          <div id="bot-actions"></div><p id="bot-action-status" role="status"></p>
        </section>
        <section id="bot-room-reminder" hidden aria-labelledby="bot-reminder-title">
          <h3 id="bot-reminder-title">Срок этого договора</h3>
          <form id="bot-date-form">
            <label for="bot-due-date">Дата для личного напоминания</label>
            <input type="date" id="bot-due-date" required>
            <div class="kb-form-actions">
              <button id="bot-due-save" type="submit">Сохранить</button>
              <button id="bot-due-clear" class="kb-link" type="button">Убрать дату</button>
            </div>
          </form>
          <p id="bot-room-status" role="status"></p>
          <button id="bot-room-retry" class="kb-link" type="button" hidden>Повторить загрузку даты</button>
        </section>
        <section aria-labelledby="bot-list-title">
          <div class="kb-section-head"><h3 id="bot-list-title">Мои сроки</h3>
            <button type="button" id="bot-refresh" class="kb-link">Обновить</button></div>
          <p class="kb-explain">Пока приложение открыто, я напомню за три дня, в день срока и при просрочке.</p>
          <p id="bot-list-status" role="status"></p>
          <ul id="bot-list"></ul>
        </section>
      </div>
    </dialog>`;
  document.body.append(root);
  document.body.classList.add("kb-present");
  const launcher = id("bot-launcher");
  const panel = id("bot-panel");
  const video = root.querySelector("video");
  const counter = root.querySelector(".kb-count");
  const notice = id("bot-notice");
  const dateInput = id("bot-due-date");
  let reminders = [];
  let savedDate;
  let writing = false;
  let dateLoading = false;
  let listRequest = 0;
  let noticeTimer;
  let midnightTimer;
  let announced = "";

  function updateMotion() {
    if (motion.matches || document.hidden || panel.open) {
      video.pause();
      if (motion.matches && video.hasAttribute("src")) {
        video.removeAttribute("src");
        video.load();
      }
      return;
    }
    if (!video.hasAttribute("src")) video.src = "/media/kepildik-bot.webm";
    video.play().catch(() => { /* The poster also works as the launcher. */ });
  }
  motion.addEventListener("change", updateMotion);
  updateMotion();

  function action(label, run) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.onclick = () => {
      id("bot-action-status").textContent = "";
      run();
    };
    id("bot-actions").append(button);
    return button;
  }

  function focusControl(control) {
    if (!(control instanceof HTMLElement) || !control.isConnected || control.closest("[hidden], [inert]") || control.matches(":disabled")) {
      const status = id("bot-chat-view") && !id("bot-chat-view").hidden ? id("bot-navigation-status") : id("bot-action-status");
      status.textContent = "Этот шаг сейчас недоступен. Проверьте состояние договора.";
      return false;
    }
    for (let ancestor = control.parentElement; ancestor; ancestor = ancestor.parentElement) {
      if (ancestor instanceof HTMLDetailsElement) ancestor.open = true;
    }
    if (panel.open) panel.close();
    if (control.tabIndex < 0 && !control.hasAttribute("tabindex")) control.tabIndex = -1;
    control.focus({preventScroll:true});
    control.scrollIntoView({block:"center", behavior:"instant"});
    return true;
  }

  if (inRoom) {
    document.addEventListener("assistant-focus-control", event => focusControl(event.detail?.control));
    action("Заполнить предмет", () => focusControl(id("subject")));
    action("Указать объём и ставку", () => {
      const quantity = document.querySelector('#items input[data-key="quantity"]');
      if (quantity) {
        focusControl(quantity);
      } else {
        id("builder").open = true;
        focusControl(id("builder-quantity"));
      }
    });
    const template = id("room-chat-template");
    if (template instanceof HTMLTemplateElement) {
      const mainView = id("bot-main-view");
      const chatView = document.createElement("div");
      chatView.id = "bot-chat-view";
      chatView.className = "kb-body";
      chatView.hidden = true;
      const back = document.createElement("button");
      back.type = "button";
      back.id = "bot-chat-back";
      back.className = "kb-link";
      back.textContent = "Мои сроки";
      const navigationStatus = document.createElement("p");
      navigationStatus.id = "bot-navigation-status";
      navigationStatus.setAttribute("role", "status");
      chatView.append(back, navigationStatus, template.content.cloneNode(true));
      panel.append(chatView);

      function showChat() {
        navigationStatus.textContent = "";
        mainView.hidden = true;
        chatView.hidden = false;
        chatView.scrollTop = 0;
        if (panel.open) id("bot-close").focus({preventScroll:true});
        document.dispatchEvent(new Event("bot-chat-opened"));
      }
      const openChat = action("В чат помощника", showChat);
      openChat.id = "bot-chat-open";
      openChat.setAttribute("aria-controls", chatView.id);

      function showActions() {
        chatView.hidden = true;
        mainView.hidden = false;
        if (savedDate === undefined || dateInput.value === (savedDate || "")) void readDate();
        void refreshList();
      }
      back.onclick = () => {
        showActions();
        openChat.focus();
      };
      document.addEventListener("assistant-open-reminders", () => {
        showActions();
        (dateInput.disabled ? openChat : dateInput).focus();
      });

      const steps = id("manager-steps");
      if (steps) {
        const guidance = id("bot-guidance");
        function showNextStep() {
          const firstStep = steps.firstElementChild?.textContent;
          guidance.textContent = firstStep || "";
          guidance.hidden = !firstStep;
        }
        new MutationObserver(showNextStep).observe(steps, {childList:true});
        showNextStep();
      }
      document.dispatchEvent(new Event("bot-chat-ready"));
    }
  } else if (atHome) {
    action("Создать комнату", () => {
      const toggle = id("room-toggle");
      if (toggle.getAttribute("aria-expanded") !== "true") toggle.click();
      const control = id("create");
      focusControl(control.disabled && !id("invites").hidden ? id("invites") : control);
    });
    action("Найти договор", () => {
      const control = id("history-toggle");
      if (control.getAttribute("aria-expanded") !== "true") control.click();
      focusControl(id("history-search"));
    });
  } else {
    action("Перейти к моим договорам", () => location.assign("/#contract-history"));
  }

  async function request(url, options = {}) {
    const response = await fetch(url, {cache:"no-store", ...options});
    if (response.status === 401) {
      throw new Error("Время сессии истекло. Войдите в аккаунт повторно.");
    }
    if (!response.ok) throw new Error("Запрос не выполнен. Попробуйте ещё раз.");
    return response.json();
  }

  function calendarToday() {
    const today = new Date();
    return Date.UTC(today.getFullYear(), today.getMonth(), today.getDate());
  }

  function dueLabel(days) {
    if (days < 0) return "Срок прошёл";
    if (days === 0) return "Сегодня";
    if (days === 1) return "Завтра";
    if (days <= 3) return "Через " + days + " дня";
    return "";
  }

  function dismissNotice() {
    clearTimeout(noticeTimer);
    notice.textContent = "";
  }

  function renderReminders() {
    const today = calendarToday();
    const list = id("bot-list");
    const fragment = document.createDocumentFragment();
    const urgent = [];
    for (const reminder of reminders) {
      const due = Date.parse(reminder.due_date + "T00:00:00Z");
      const days = (due - today) / 86400000;
      const li = document.createElement("li");
      const title = document.createElement("a");
      title.textContent = reminder.title || "Договор";
      title.href = reminder.url;
      const timing = document.createElement("div");
      const date = document.createElement("time");
      date.dateTime = reminder.due_date;
      date.textContent = dayFormatter.format(due);
      const relative = dueLabel(days);
      if (relative) {
        const flag = document.createElement("strong");
        flag.textContent = relative;
        flag.className = days < 0 ? "kb-overdue" : "kb-soon";
        timing.append(flag);
        urgent.push(reminder);
      }
      timing.append(date);
      li.append(title, timing);
      fragment.append(li);
    }
    list.replaceChildren(fragment);
    id("bot-list-status").textContent = reminders.length ? "" : "Пока нет сохранённых сроков. Дату можно задать в комнате договора.";
    counter.hidden = urgent.length === 0;
    counter.textContent = String(urgent.length);
    const countLabel = "Помощник KepilDik" + (urgent.length ? ", напоминаний " + urgent.length : "");
    launcher.setAttribute("aria-label", countLabel);
    if (!urgent.length) {dismissNotice(); announced = ""; return;}
    if (!panel.open && !document.hidden) {
      // Participants in the same room have distinct links and personal deadlines.
      const signature = today + "/" + urgent.map(item => item.url + "-" + item.due_date).join(",");
      if (signature === announced) return;
      announced = signature;
      // Keep only an opaque, non-security checksum. Titles and links never enter storage.
      let checksum = 2166136261;
      for (const char of signature) checksum = Math.imul(checksum ^ char.charCodeAt(0), 16777619);
      const marker = String(checksum >>> 0);
      try {
        if (sessionStorage.getItem("kepildik.reminderNotice") === marker) return;
        sessionStorage.setItem("kepildik.reminderNotice", marker);
      } catch { /* The in-memory signature still suppresses repeated refreshes. */ }
      const first = urgent[0];
      const days = (Date.parse(first.due_date + "T00:00:00Z") - today) / 86400000;
      notice.textContent = dueLabel(days) + " · " + (first.title || "Договор");
      clearTimeout(noticeTimer);
      noticeTimer = setTimeout(dismissNotice, 8500);
    }
  }

  async function refreshList() {
    const version = ++listRequest;
    id("bot-refresh").disabled = true;
    try {
      const data = await request("/api/reminders");
      if (version !== listRequest) return;
      reminders = data.reminders.filter(item => typeof item.title === "string" &&
        /^\/room\/[A-Za-z0-9_-]{43}$/.test(item.url) && /^\d{4}-\d{2}-\d{2}$/.test(item.due_date) &&
        Number.isFinite(Date.parse(item.due_date + "T00:00:00Z")))
        .sort((a, b) => a.due_date.localeCompare(b.due_date) || a.room_id - b.room_id);
      renderReminders();
    } catch (error) {
      if (version !== listRequest) return;
      reminders = [];
      id("bot-list").replaceChildren();
      counter.hidden = true;
      launcher.setAttribute("aria-label", "Помощник KepilDik");
      dismissNotice();
      id("bot-list-status").textContent = "Не удалось загрузить сроки. " + error.message;
    } finally {
      if (version === listRequest) id("bot-refresh").disabled = false;
    }
  }

  function updateDateControls() {
    const locked = writing || dateLoading || savedDate === undefined;
    dateInput.disabled = locked;
    id("bot-due-save").disabled = locked || !dateInput.value || dateInput.value === savedDate;
    id("bot-due-clear").hidden = !savedDate;
    id("bot-due-clear").disabled = locked;
  }

  async function readDate() {
    if (writing || dateLoading) return;
    dateLoading = true;
    id("bot-room-retry").hidden = true;
    updateDateControls();
    try {
      const data = await request(roomEndpoint);
      savedDate = data.due_date;
      dateInput.value = savedDate || "";
      id("bot-room-status").textContent = "";
    } catch (error) {
      savedDate = undefined;
      id("bot-room-status").textContent = "Не удалось загрузить дату. " + error.message;
      id("bot-room-retry").hidden = false;
    } finally {
      dateLoading = false;
      updateDateControls();
    }
  }

  async function writeDate(value) {
    if (writing || dateLoading || savedDate === undefined || savedDate === value) return;
    writing = true;
    updateDateControls();
    id("bot-room-status").textContent = "Сохраняю…";
    try {
      const data = await request(roomEndpoint, {
        method:"PUT", headers:{"Content-Type":"application/json"}, body:JSON.stringify({due_date:value}),
      });
      savedDate = data.due_date;
      dateInput.value = savedDate || "";
      id("bot-room-status").textContent = savedDate ? "Дата сохранена." : "Дата удалена.";
      await refreshList();
    } catch (error) {
      id("bot-room-status").textContent = "Не удалось сохранить дату. " + error.message;
    } finally {
      writing = false;
      updateDateControls();
    }
  }

  if (inRoom) {
    id("bot-room-reminder").hidden = false;
    dateInput.addEventListener("input", updateDateControls);
    id("bot-room-retry").onclick = readDate;
    id("bot-date-form").onsubmit = event => {
      event.preventDefault();
      if (dateInput.reportValidity()) void writeDate(dateInput.value);
    };
    id("bot-due-clear").onclick = () => writeDate(null);
    updateDateControls();
  }

  function scheduleMidnight() {
    clearTimeout(midnightTimer);
    if (document.hidden) return;
    const next = new Date();
    next.setHours(24, 0, 0, 50);
    midnightTimer = setTimeout(() => {
      void refreshList();
      scheduleMidnight();
    }, Math.max(50, next.getTime() - Date.now()));
  }

  launcher.onclick = () => {
    dismissNotice();
    if (panel.open) return;
    panel.showModal();
    if (inRoom) id("bot-chat-open")?.click();
    launcher.setAttribute("aria-expanded", "true");
    updateMotion();
    if (!inRoom) void refreshList();
  };
  panel.addEventListener("close", () => {
    launcher.setAttribute("aria-expanded", "false");
    updateMotion();
  });
  id("bot-close").onclick = () => panel.close();
  id("bot-refresh").onclick = refreshList;
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) dismissNotice();
    else void refreshList();
    scheduleMidnight();
    updateMotion();
  });
  window.addEventListener("pageshow", event => {
    if (event.persisted) {void refreshList(); scheduleMidnight(); updateMotion();}
  });
  void refreshList();
  scheduleMidnight();
})();
