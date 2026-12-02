"use strict";
(() => {
  const byId = (id) => document.getElementById(id);
  async function api(path, body, method = "POST") {
    const options = body === undefined ? {} : {method, headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)};
    const response = await fetch(path, options);
    const result = await response.json();
    if (!response.ok) {
      const error = new Error(result.error || "Не удалось выполнить запрос.");
      error.status = response.status;
      throw error;
    }
    return result;
  }
  async function logout(destination) {
    await api("/api/auth/logout", {});
    if (destination) location.replace(destination);
    else location.reload();
  }
  function partyEditor() {
    const after = byId("qualification");
    if (!after || !location.pathname.startsWith("/room/")) return;
    const box = document.createElement("details");
    box.className = "qualification card";
    const summary = document.createElement("summary");
    const title = document.createElement("h2");
    title.textContent = "Стороны договора";
    summary.append(title);
    const description = document.createElement("p");
    description.className = "muted";
    description.textContent = "Эти сведения увидит второй участник. Они попадут в PDF после согласования редакции.";
    const form = document.createElement("form");
    const fields = document.createElement("div");
    fields.className = "q-fields";
    const values = {};
    for (const [name, caption] of [["name","Ваше ФИО или наименование организации"],
                                  ["signer","ФИО подписанта"],["authority","Основание полномочий"]]) {
      const label = document.createElement("label");
      label.textContent = caption;
      const input = document.createElement("input");
      input.id = "party-" + name;
      input.name = name; input.maxLength = 240; values[name] = input;
      label.append(input); fields.append(label);
    }
    const save = document.createElement("button");
    save.type = "submit"; save.className = "small"; save.textContent = "Сохранить сведения своей стороны";
    const other = document.createElement("p");
    const note = document.createElement("p");
    note.setAttribute("role", "status");
    form.append(fields, save, other, note);
    box.append(summary, description, form);
    after.after(box);
    let base = null, dirty = false, busy = false;
    function display() {
      if (typeof state === "undefined" || !state?.party_details) return;
      const own = state.party_details[state.role];
      if (!dirty) {
        base = state.version;
        for (const key in values) values[key].value = own[key];
      }
      const peer = state.party_details[state.role === "customer" ? "contractor" : "customer"];
      other.textContent = "Другая сторона: " + (Object.values(peer).filter(Boolean).join(" · ") || "сведения ещё не указаны.");
      save.disabled = !dirty || busy;
    }
    form.addEventListener("input", () => {dirty = true; note.textContent = ""; display();});
    form.onsubmit = async event => {
      event.preventDefault();
      if (busy || base === null) return;
      if (state.version !== base) {
        base = state.version;
        note.textContent = "Редакция изменилась. Проверьте сведения обеих сторон и нажмите «Сохранить» ещё раз.";
        return;
      }
      const body = {version: base};
      for (const key in values) body[key] = values[key].value;
      busy = true; fields.inert = true; display();
      try {
        const next = await api("/api" + location.pathname + "/party", body, "PUT");
        dirty = false; drawState(next);
        note.textContent = "Сведения сохранены в редакции " + next.version + ".";
      } catch(error) {
        note.textContent = error.message;
        if (error.status === 409) await refresh();
      } finally {busy = false; fields.inert = false; display();}
    };
    save.disabled = true;
    document.addEventListener("room-state-changed", display);
    display();
  }
  const gate = byId("auth-gate");
  if (!gate) {
    partyEditor();
    const signOut = byId("profile-logout");
    if (signOut) {
      byId("profile-account").hidden = false;
      signOut.onclick = async () => {
        signOut.disabled = true;
        try {
          await logout("/");
        } catch {
          signOut.textContent = "Повторить выход";
          signOut.disabled = false;
        }
      };
    }
    api("/api/auth/me").then(user => {
      if (signOut) byId("account-login").textContent = user.login;
    }).catch(error => {if(error.status === 401) location.reload();});
    return;
  }
  const welcome = byId("welcome");
  const form = byId("auth-form");
  const video = byId("auth-video");
  const motionButton = byId("auth-motion");
  const motionPreference = matchMedia("(prefers-reduced-motion: reduce)");
  let motionPaused = false, videoFailed = false;
  function updateVideo() {
    const active = !gate.hidden && !document.hidden && !!video.dataset.src && !videoFailed;
    if (!active || motionPreference.matches) {
      video.pause(); video.classList.remove("is-playing"); motionButton.hidden = true;
      return;
    }
    if (motionPaused) {
      video.pause();
      video.classList.toggle("is-playing", video.readyState >= 2);
      motionButton.hidden = false; motionButton.textContent = "Включить фон";
      return;
    }
    if (!video.hasAttribute("src")) video.src = video.dataset.src;
    video.play().catch(error => {
      if (error.name === "NotAllowedError" && !gate.hidden && !document.hidden && !motionPreference.matches) {
        motionPaused = true; motionButton.hidden = false; motionButton.textContent = "Включить фон";
      }
    });
  }
  video.addEventListener("playing", () => {
    if (gate.hidden || document.hidden || motionPreference.matches) { updateVideo(); return; }
    video.classList.add("is-playing"); motionButton.hidden = false;
    motionButton.textContent = "Приостановить фон";
  });
  video.addEventListener("error", () => { videoFailed = true; updateVideo(); });
  motionButton.onclick = () => {
    motionPaused = !motionPaused;
    motionButton.textContent = motionPaused ? "Включить фон" : "Приостановить фон";
    updateVideo();
  };
  motionPreference.addEventListener("change", updateVideo);
  document.addEventListener("visibilitychange", updateVideo);
  window.addEventListener("pagehide", () => video.pause());
  window.addEventListener("pageshow", updateVideo);

  let register = false, submitting = false;
  function maskPassword() {
    form.elements.password.type = "password";
    form.elements.confirm.type = "password";
    byId("show-secret").setAttribute("aria-pressed", "false");
    byId("show-secret").setAttribute("aria-label", "Показать пароль");
  }
  function setMode(mode) {
    register = mode === "register";
    form.elements.accepted_terms_version.checked = false;
    byId("auth-error").textContent = "";
    byId("mode-register").setAttribute("aria-pressed", String(register));
    byId("mode-login").setAttribute("aria-pressed", String(!register));
    byId("auth-title").textContent = register ? "Создать аккаунт" : "Войти в аккаунт";
    byId("submit").textContent = register ? "Создать аккаунт" : "Войти";
    byId("password-tip").hidden = !register;
    form.elements.password.autocomplete = register ? "new-password" : "current-password";
    form.elements.password.minLength = register ? 12 : 1;
    if (register) form.elements.password.setAttribute("aria-describedby", "password-tip");
    else form.elements.password.removeAttribute("aria-describedby");
    byId("confirm-field").hidden = !register;
    form.elements.confirm.disabled = !register;
    form.elements.confirm.required = register;
    form.elements.confirm.value = "";
    form.elements.confirm.setCustomValidity("");
    maskPassword();
  }
  byId("show-secret").onclick = () => {
    if (form.elements.password.type === "text") { maskPassword(); return; }
    form.elements.password.type = "text";
    form.elements.confirm.type = "text";
    byId("show-secret").setAttribute("aria-pressed","true");
    byId("show-secret").setAttribute("aria-label","Скрыть пароль");
  };
  function checkConfirmation() {
    const mismatch = register && form.elements.confirm.value && form.elements.confirm.value !== form.elements.password.value;
    form.elements.confirm.setCustomValidity(mismatch ? "Введённые пароли различаются." : "");
  }
  form.addEventListener("input", () => { checkConfirmation(); byId("auth-error").textContent = ""; });
  if (welcome) {
    const slides = [
      {
        label: "Допуск", title: "Сначала — доверие.", photo: "qualification",
        alt: "Исполнитель показывает заказчице образец материала и чертёж.",
        description: "Исполнитель описывает опыт и показывает образец. Заказчик проверяет сведения и решает вопрос допуска к конкретному заказу.",
        risk: "Начать работу без проверки подходящего опыта. Допуск не гарантирует качество."
      },
      {
        label: "Условия", title: "Одна задача. Ясная цена.", photo: "scope",
        alt: "Инженер сверяет размеры на чертеже перед расчётом сметы.",
        description: "Зафиксируйте объём, ставку и критерии приёмки. Сервис посчитает сумму и покажет расхождения предложений.",
        risk: "Разные ожидания по объёму, стоимости и результату работы."
      },
      {
        label: "AI-менеджер", title: "Обсудить. Уточнить. Решить.", photo: "manager",
        alt: "Руководитель проекта обсуждает с коллегой условия за ноутбуком.",
        description: "AI помогает разобрать условия и сформулировать вопросы в общей переписке. При недоступности модели можно выбрать подсказки по правилам.",
        risk: "Пропущенные вопросы. AI может ошибаться — проверяйте его предложения."
      },
      {
        label: "Документы", title: "Из документа — в условия.", photo: "scan",
        alt: "Специалист фотографирует бумажную спецификацию смартфоном.",
        description: "Распознайте документ, сверьте текст и выберите сведения для передачи AI. Проект предмета и условий можно дополнить вручную.",
        risk: "Ошибки переноса данных. Распознавание и предложения требуют вашей проверки."
      },
      {
        label: "Подтверждение", title: "Одна редакция. Две стороны.", photo: "approval",
        alt: "Два участника проекта вместе проверяют окончательную редакцию документа.",
        description: "Оба участника подтверждают условия. Затем можно выпустить PDF с QR и отдельно подписать его ЭЦП. Правки сбрасывают прежние подтверждения.",
        risk: "Работа по разным редакциям. QR проверяет связь с редакцией, а не полномочия подписанта."
      }
    ];
    let current = 0, paused = matchMedia("(prefers-reduced-motion: reduce)").matches;
    let timer;
    const speak = byId("intro-speak");
    const audioStatus = byId("intro-audio-status");
    let narration = null;
    speak.title = "Голос Alexey · Higgsfield";
    function updatePauseLabel() {
      byId("intro-pause").textContent = paused && !narration ? "Продолжить" : "Пауза";
    }
    function stopSpeech() {
      if (narration) {
        narration.pause();
        narration.removeAttribute("src");
        narration.load();
        narration = null;
      }
      speak.setAttribute("aria-pressed", "false");
      speak.textContent = "Озвучить";
      audioStatus.textContent = "";
      updatePauseLabel();
    }
    function schedule() {
      clearTimeout(timer);
      updatePauseLabel();
      if (!paused && !welcome.hidden && !document.hidden) timer = setTimeout(() => show(current + 1), 10000);
    }
    function showPhoto() {
      if (welcome.hidden) return;
      const photo = byId("intro-photo");
      photo.alt = slides[current].alt;
      const url = "/media/welcome/" + slides[current].photo + ".webp";
      if (photo.getAttribute("src") !== url) photo.setAttribute("src", url);
    }
    function show(index) {
      current = (index + slides.length) % slides.length;
      stopSpeech();
      const {label, title, description, risk} = slides[current];
      byId("intro-category").textContent = label;
      byId("intro-title").textContent = title;
      byId("intro-description").textContent = description;
      byId("intro-risk").textContent = risk;
      byId("intro-count").textContent = `${current + 1} / ${slides.length}`;
      showPhoto();
      [...byId("intro-progress").children].forEach((button, i) => {
        if (i === current) button.setAttribute("aria-current", "step");
        else button.removeAttribute("aria-current");
      });
      schedule();
    }
    slides.forEach((slide, i) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = slide.label;
      button.setAttribute("aria-label", `Шаг ${i + 1}. ${slide.label}`);
      button.onclick = () => {paused = true; show(i);};
      byId("intro-progress").append(button);
    });
    const roomLink = location.pathname.startsWith("/room/");
    const landing = location.pathname === "/welcome";
    const accountLanding = landing && document.body.hasAttribute("data-account-landing");
    if (landing) document.title = "KepilDik.kz — Стартовая страница";
    if (accountLanding) {
      byId("intro-skip").textContent = "В личный кабинет ↗";
      byId("intro-start").textContent = "Перейти в кабинет ↗";
    }
    let opener = byId("intro-skip");
    function displayScreen(focus = false) {
      const mode = location.hash.slice(1);
      const signingIn = !landing && (mode === "login" || mode === "register" ||
        ((roomLink || location.pathname === "/profile") && mode !== "intro"));
      const wasInForm = !gate.hidden;
      welcome.hidden = signingIn; gate.hidden = !signingIn;
      if (signingIn) {
        clearTimeout(timer); stopSpeech();
        setMode(mode === "register" ? mode : "login");
        if (focus && !wasInForm) byId("auth-title").focus({preventScroll: true});
      } else {
        form.reset(); maskPassword(); showPhoto(); schedule();
        if (focus) opener.focus({preventScroll: true});
      }
      updateVideo();
    }
    function navigate(mode) {
      if (submitting) return;
      if (landing && (mode === "login" || mode === "register")) {
        location.assign(accountLanding ? "/" : "/#" + mode);
        return;
      }
      if (location.hash !== "#" + mode) history.pushState(null, "", "#" + mode);
      displayScreen(true);
    }
    function closeAuth() {
      if (submitting) return;
      if (!byId("invitation").hidden) { location.assign("/"); return; }
      navigate("intro");
    }
    byId("auth-title").tabIndex = -1;
    byId("intro-start").onclick = event => { opener = event.currentTarget; navigate("register"); };
    byId("intro-skip").onclick = event => { opener = event.currentTarget; navigate("login"); };
    byId("mode-register").onclick = () => { if (!register) navigate("register"); };
    byId("mode-login").onclick = () => { if (register) navigate("login"); };
    byId("auth-close").onclick = closeAuth;
    document.addEventListener("keydown", event => { if (event.key === "Escape" && !gate.hidden) closeAuth(); });
    window.addEventListener("hashchange", () => displayScreen(true));
    byId("intro-next").onclick = () => {paused = true; show(current + 1);};
    byId("intro-prev").onclick = () => {paused = true; show(current - 1);};
    byId("intro-pause").onclick = () => {if (narration) {stopSpeech(); paused = true;} else paused = !paused; schedule();};
    async function playNarration() {
      paused = true;
      const clip = new Audio(`/audio/intro-${current + 1}.mp3`);
      clip.preload = "none";
      narration = clip;
      schedule();
      speak.setAttribute("aria-pressed", "true");
      speak.textContent = "Остановить";
      audioStatus.textContent = "Загрузка озвучки…";
      const failed = () => {
        if (narration !== clip) return;
        stopSpeech();
        audioStatus.textContent = "Не удалось воспроизвести запись. Нажмите «Озвучить», чтобы повторить.";
      };
      clip.onended = () => {
        if (narration !== clip) return;
        if (welcome.hidden || document.hidden || current === slides.length - 1) {
          stopSpeech();
          return;
        }
        show(current + 1);
        void playNarration();
      };
      clip.onerror = failed;
      try {
        await clip.play();
        if (narration === clip) audioStatus.textContent = "Говорит Алексей";
      } catch {failed();}
    };
    speak.onclick = () => {
      if (narration) {stopSpeech(); return;}
      void playNarration();
    };
    document.addEventListener("visibilitychange", () => {if(document.hidden) stopSpeech(); schedule();});
    window.addEventListener("pagehide", () => {clearTimeout(timer); stopSpeech();});
    displayScreen();
    show(0);
  }
  const message = (error) => {byId("auth-error").textContent = error.message;};
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (submitting) return;
    checkConfirmation();
    if (!form.reportValidity()) return;
    submitting = true; byId("submit").disabled = true;
    try {
      const terms = form.elements.accepted_terms_version;
      await api("/api/auth/" + (register ? "register" : "login"), {
        login: form.elements.login.value,
        password: form.elements.password.value,
        accepted_terms_version: terms.checked ? terms.value : null
      });
      const destination = new URL(location.href);
      destination.hash = "";
      history.replaceState(null, "", destination);
      location.reload();
    } catch(error) {message(error); submitting = false; byId("submit").disabled = false;}
  };
  const roomApi = "/api" + location.pathname;
  byId("switch-user").onclick = () => logout().catch(message);
  byId("accept").onclick = async () => {
    byId("accept").disabled = true;
    try {await api(roomApi + "/join", {}); location.reload();}
    catch(error) {message(error); byId("accept").disabled = false;}
  };
  if (!location.pathname.startsWith("/room/")) return;
  api("/api/auth/me").then(async user => {
    byId("credentials").hidden = true;
    byId("invitation").hidden = false;
    byId("invite-description").textContent = "Аккаунт " + user.login;
    const info = await api(roomApi + "/invitation");
    if (info.membership === "member") {location.reload(); return;}
    const role = info.role === "customer" ? "заказчик" : "исполнитель";
    byId("invite-description").textContent = "За аккаунтом " + user.login + " будет закреплена роль «" + role + "».";
    byId("accept").hidden = false;
  }).catch(error => {if(error.status !== 401) message(error);});
})();
