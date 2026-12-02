"use strict";
(() => {
  if (location.pathname !== "/") return;
  const id = name => document.getElementById(name);
  const stage = id("folder-stage"), toggle = id("history-toggle");
  let contracts = [], loaded = false, loading = false;
  function el(tag, text, className) {
    const item = document.createElement(tag);
    if (text !== undefined) item.textContent = text;
    if (className) item.className = className;
    return item;
  }
  function render() {
    const query = id("history-search").value.trim().toLocaleLowerCase("ru");
    const status = id("history-filter").value;
    const filtered = contracts.filter(item => (status === "all" || item.status === status) &&
      (`${item.subject} ${item.id}`).toLocaleLowerCase("ru").includes(query));
    const list = id("history-list"); list.replaceChildren();
    id("history-count").textContent = `${contracts.length} ${new Intl.PluralRules("ru").select(contracts.length) === "one" ? "договор" : new Intl.PluralRules("ru").select(contracts.length) === "few" ? "договора" : "договоров"}`;
    id("history-message").textContent = !contracts.length ? "Здесь появятся созданные вами заказы и принятые приглашения." :
      !filtered.length ? "Договоры не найдены. Измените поиск или статус." : `${filtered.length} из ${contracts.length} · Сначала новые заказы`;
    for (const item of filtered) {
      const card = el("article", undefined, "contract-sheet");
      const top = el("div", undefined, "contract-sheet-top");
      top.append(el("span", `ДЕЛО № ${String(item.id).padStart(3,"0")}`), el("span", item.status === "agreed" ? "Согласован" : "На согласовании", `contract-status ${item.status}`));
      card.append(top, el("h3", item.subject), el("p", item.role === "customer" ? "Вы — заказчик" : "Вы — исполнитель", "contract-role"));
      const ruled = el("div", undefined, "contract-ruled"); ruled.setAttribute("aria-hidden", "true");card.append(ruled);
      const details = el("dl");
      details.append(el("dt", "Редакция"),el("dd", String(item.version)), el("dt", "Общая сумма"),
        el("dd", item.total === null ? "Ещё не согласована" : new Intl.NumberFormat("ru-RU").format(item.total) + " ₸"));
      const open = el("a", "Открыть договор ↗", "contract-open");
      if (!/^\/room\/[A-Za-z0-9_-]{43}$/.test(item.url)) continue;
      open.href = item.url;card.append(details,open);list.append(card);
    }
  }
  async function load() {
    if (loading) return;
    loading = true; id("history-refresh").disabled = true;
    id("history-message").textContent = "Загружаем договоры…";
    try {
      const response = await fetch("/api/contracts", {cache:"no-store"});
      if (!response.ok) throw new Error(response.status === 401 ? "Сессия завершилась. Войдите в аккаунт повторно." : "Не удалось загрузить историю. Нажмите «Обновить».");
      const data = await response.json();
      if (!Array.isArray(data.contracts)) throw new Error("Не удалось прочитать историю. Нажмите «Обновить».");
      contracts = data.contracts; loaded = true; render();
    } catch(error) {
      id("history-list").replaceChildren();
      id("history-message").textContent = error.message;
    } finally {loading = false; id("history-refresh").disabled = false;}
  }
  toggle.onclick = () => {
    const open = toggle.getAttribute("aria-expanded") !== "true";
    toggle.setAttribute("aria-expanded", String(open));
    toggle.textContent = open ? "Закрыть папку ↙" : "Открыть папку ↗";
    stage.classList.toggle("folder-is-open",open);
    id("history-content").hidden = !open;
    if (open && !loaded) void load();
  };
  stage.addEventListener("keydown", event => {
    if(event.key === "Escape" && toggle.getAttribute("aria-expanded") === "true") {toggle.click();toggle.focus();}
  });
  id("history-search").addEventListener("input",render);
  id("history-filter").addEventListener("change",render);
  id("history-refresh").onclick = load;
  document.addEventListener("contracts-changed",()=>{loaded=false;if(toggle.getAttribute("aria-expanded") === "true")void load();});
})();
