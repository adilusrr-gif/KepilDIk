"use strict";

(() => {
  if (location.pathname !== "/") return;

  const byId = name => document.getElementById(name);
  const toggle = byId("history-toggle");
  const search = byId("history-search");
  const filter = byId("history-filter");
  const refresh = byId("history-refresh");
  const list = byId("history-list");
  const message = byId("history-message");
  const count = byId("history-count");
  const plural = new Intl.PluralRules("ru");
  const number = new Intl.NumberFormat("ru-RU");
  const nouns = {one: "договор", few: "договора"};
  const roomPath = /^\/room\/[A-Za-z0-9_-]{43}$/;

  let contracts = null;
  let request = null;

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function cardFor(item) {
    const card = el("article", undefined, "contract-sheet");
    const top = el("div", undefined, "contract-sheet-top");
    const agreed = item.status === "agreed";
    top.append(
      el("span", "№ " + String(item.id).padStart(3, "0")),
      el("span", agreed ? "Согласован" : "На согласовании", agreed ? "contract-status agreed" : "contract-status")
    );

    const details = el("dl");
    const amount = item.total === null ? "Ещё не согласована" : number.format(item.total) + " ₸";
    details.append(el("dt", "Редакция"), el("dd", item.version), el("dt", "Общая сумма"), el("dd", amount));

    const open = el("a", "Открыть договор", "contract-open");
    open.href = item.url;
    open.setAttribute("aria-label", "Открыть договор «" + item.subject + "», № " + item.id);
    const arrow = el("span", "→");
    arrow.setAttribute("aria-hidden", "true");
    open.append(arrow);

    const role = item.role === "customer" ? "Заказчик" : "Исполнитель";
    card.append(top, el("h3", item.subject), el("p", "Ваша роль · " + role, "contract-role"), details, open);
    return card;
  }

  function render() {
    if (contracts === null) return;
    const query = search.value.trim().toLocaleLowerCase("ru");
    const filtered = contracts.filter(item => {
      const text = (item.subject + " № " + String(item.id).padStart(3, "0")).toLocaleLowerCase("ru");
      return (filter.value === "all" || item.status === filter.value) && text.includes(query);
    });
    list.replaceChildren(...filtered.map(cardFor));
    count.textContent = contracts.length + " " + (nouns[plural.select(contracts.length)] || "договоров");

    if (!contracts.length) {
      message.textContent = "Здесь появятся созданные вами заказы и принятые приглашения.";
    } else if (!filtered.length) {
      message.textContent = "Договоры не найдены. Измените поиск или статус.";
    } else {
      message.textContent = "Показано " + filtered.length + " из " + contracts.length + " · Сначала новые";
    }
  }

  async function load() {
    request?.abort();
    const current = new AbortController();
    request = current;
    refresh.disabled = true;
    list.setAttribute("aria-busy", "true");
    message.textContent = "Загружаем договоры…";

    let errorMessage = "Не удалось загрузить историю. Нажмите «Обновить».";
    try {
      const response = await fetch("/api/contracts", {cache: "no-store", signal: current.signal});
      if (response.status === 401) errorMessage = "Сессия завершилась. Войдите в аккаунт повторно.";
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (!Array.isArray(data.contracts) || !data.contracts.every(item => item && roomPath.test(item.url))) {
        throw new Error();
      }
      if (current.signal.aborted) return;
      contracts = data.contracts;
      render();
    } catch {
      if (current.signal.aborted) return;
      contracts = null;
      list.replaceChildren();
      count.textContent = "—";
      message.textContent = errorMessage;
    } finally {
      if (request === current) {
        request = null;
        refresh.disabled = false;
        list.setAttribute("aria-busy", "false");
      }
    }
  }

  function loadOnOpen() {
    if (contracts === null && !request) void load();
  }

  function invalidate() {
    contracts = null;
    request?.abort();
    request = null;
    if (toggle.getAttribute("aria-expanded") === "true") {
      void load();
    } else {
      list.replaceChildren();
      list.setAttribute("aria-busy", "false");
      refresh.disabled = false;
      count.textContent = "";
      message.textContent = "";
    }
  }

  search.addEventListener("input", render);
  filter.addEventListener("change", render);
  refresh.addEventListener("click", load);
  document.addEventListener("archive-opened", loadOnOpen);
  document.addEventListener("contracts-changed", invalidate);
  window.addEventListener("pageshow", event => { if (event.persisted) invalidate(); });
  if (toggle.getAttribute("aria-expanded") === "true") loadOnOpen();
})();
