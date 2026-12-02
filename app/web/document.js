"use strict";
(() => {
  const mount = document.getElementById("workflow-documents");
  if (!mount || !/^\/room\/[A-Za-z0-9_-]+$/.test(location.pathname)) return;
  const base = "/api" + location.pathname;
  const endpoint = base + "/document";
  const parties = {customer: "Заказчик", contractor: "Исполнитель"};
  const verdicts = {valid:"Криптопроверка пройдена", invalid:"Валидатор отклонил ЭЦП", indeterminate:"Валидатор не подтвердил ЭЦП"};
  function tag(name, text) {
    const elem = document.createElement(name);
    if (text) elem.textContent = text;
    return elem;
  }
  function link(title, url, id) {
    const a = tag("a", title);
    if (id) a.id = id;
    a.href = url; a.target = "_blank"; a.rel = "noopener noreferrer";
    return a;
  }
  function line(...elements) {
    const p = tag("p");
    p.append(...elements); return p;
  }
  async function request(url, method = "GET", body) {
    const options = {method, cache:"no-store"};
    if (body) {
      options.headers = {"Content-Type":"application/json"};
      options.body = JSON.stringify(body);
    }
    const response = await fetch(url, options);
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.error || "Запрос не выполнен. Обновите комнату.");
    }
    return response;
  }
  const title = tag("h2", "Договор и электронные подписи");
  const note = tag("p"); note.setAttribute("role", "status");
  const list = tag("div");
  mount.append(title, note, list);
  let busy = false, last = "", role;
  const pdfUrl = v => endpoint + "/" + v + "/pdf";
  function button(name, run, id) {
    const b = tag("button", name); b.type = "button";
    if (id) b.id = id;
    b.onclick = async () => {
      if (busy) return;
      busy = true; b.disabled = true; note.textContent = "Выполняется…";
      try {
        await run();
        note.textContent = "Готово.";
      } catch (error) { note.textContent = error.message; }
      finally { busy = false; b.disabled = false; await refresh(); }
    };
    return b;
  }
  function toBase64(bytes) {
    let raw = "";
    for (let i=0; i<bytes.length; i+=32768) raw += String.fromCharCode(...bytes.subarray(i,i+32768));
    return btoa(raw);
  }
  function signLocally(data) {
    return new Promise((resolve, reject) => {
      const ws = new WebSocket("wss://127.0.0.1:13579/");
      const timer = setTimeout(() => finish(new Error("Истекло время ожидания NCALayer.")), 180000);
      function finish(err, value) {
        clearTimeout(timer);
        ws.onclose = ws.onerror = ws.onmessage = null;
        ws.close();
        if (err) reject(err); else resolve(value);
      }
      ws.onerror = ws.onclose = () => finish(new Error("Нет соединения с NCALayer. Запустите приложение на устройстве подписанта и повторите."));
      ws.onopen = () => ws.send(JSON.stringify({
        module:"kz.gov.pki.knca.basics", method:"sign", args:{
          format:"cms", data, signingParams:{decode:true,encapsulate:true,digested:false,tsaProfile:{}},
          signerParams:{extKeyUsageOids:["1.3.6.1.5.5.7.3.4"]}, locale:"ru"
        }
      }));
      ws.onmessage = ({data:content}) => {
        try {
          const response = JSON.parse(content);
          if (response.status === undefined) return; // Initial server version message.
          if (!response.status || !response.body?.result) throw new Error();
          const payload = response.body.result.signatures || response.body.result;
          const signature = Array.isArray(payload) ? payload[0] : payload;
          if (typeof signature !== "string" || !signature.trim()) throw new Error();
          finish(null, signature.replace(/\s/g, ""));
        } catch { finish(new Error("Подписание отменено или NCALayer не вернул контейнер. Исходный PDF сохранён.")); }
      };
    });
  }
  async function submit(doc, data) {
    await request(endpoint+"/signature", "POST", {version:doc.version, data, replace_sha256:doc.signatures[role]?.digest});
  }
  function render(data) {
    list.replaceChildren();
    const current = data.documents.find(item => item.version === data.version);
    mount.dataset.version = String(data.version);
    if (data.approved && !current) list.append(button("Выпустить PDF с QR", () => request(endpoint, "POST", {version:data.version}), "document-issue"));
    if (!data.approved) list.append(line("Выпуск текущего PDF доступен после подтверждения одной редакции обеими сторонами."));
    for (const doc of data.documents) {
      const section = tag("section");
      section.append(tag("h3", "Редакция " + doc.version + (doc.version === data.version ? "" : " · архив")),
        line(link("Скачать оригинал PDF", pdfUrl(doc.version), doc === current && "document-pdf"), " · ", link("Страница проверки QR", doc.verify, doc === current && "document-qr")));
      if (doc === current && data.approved && doc.signatures[role]?.verdict !== "valid") {
        const uploading = tag("input");
        uploading.type = "file"; uploading.accept = ".cms,.p7m,application/pkcs7-mime";
        const field = tag("label", "Готовый присоединённый CMS до 1 МиБ ");
        field.append(uploading);
        section.append(line("Откройте PDF перед подписанием. Каждая сторона подписывает этот файл собственной ЭЦП НУЦ РК."),
          button("Подписать через NCALayer", async () => {
            const bytes = new Uint8Array(await (await request(pdfUrl(doc.version))).arrayBuffer());
            const sig = await signLocally(toBase64(bytes)); await submit(doc, sig);
          }, "document-sign"), line(field), button("Загрузить мой CMS", async () => {
            const f = uploading.files[0]; if (!f || f.size > 1048576) throw new Error("Выберите присоединённый CMS до 1 МиБ.");
            await submit(doc, toBase64(new Uint8Array(await f.arrayBuffer())));
          }));
      }
      for (const side of ["customer","contractor"]) {
        const signature = doc.signatures[side];
        const p = line(parties[side] + " — ");
        if (!signature) p.append("контейнер ожидается");
        else {
          p.append(link("скачать CMS", endpoint + "/" + doc.version + "/signature/" + side),
            ". ", (verdicts[signature.verdict] || "Криптопроверка ещё не выполнена") + (signature.checked ? " · " + signature.checked : ""));
          if (data.validator) p.append(" ", button("Проверить ЭЦП", () => request(endpoint + "/" + doc.version + "/check/" + side, "POST", {})));
        }
        section.append(p);
      }
      list.append(section);
    }
    if (data.documents.length) list.append(line(link("Установить NCALayer НУЦ РК", "https://pki.gov.kz/ru/ncalayer/")),
      line("Для независимой проверки скачайте оригинал PDF и оба CMS и откройте их в доверенной системе вашей организации."));
    document.dispatchEvent(new Event("room-documents-rendered"));
  }
  let next = 0;
  async function refresh() {
    if (busy) return;
    const ticket = ++next;
    try {
      if (!role) role = (await (await request(base)).json()).role;
      const data = await (await request(endpoint)).json();
      if (ticket !== next || busy) return;
      mount.hidden = false;
      const key = JSON.stringify(data);
      if (key !== last) { render(data); last = key; }
    } catch (error) { if (mount.hidden === false) note.textContent = error.message; }
  }
  refresh();
  document.addEventListener("room-state-changed", refresh);
  setInterval(() => { if (!document.hidden) refresh(); }, 6000);
})();
