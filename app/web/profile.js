"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const owner = location.pathname === "/profile";
  const categories = {
    "Строительство": ["Монтаж перегородок", "Отделочные работы", "Укладка плитки"],
    "Слесарные работы": ["Ремонт замков", "Сборка металлоконструкций", "Монтаж трубопроводов"],
    "ИТ": ["Настройка локальной сети", "Разработка сайтов", "Обслуживание компьютеров"],
    "Другое": [],
  };
  const kinds = ["Сертификат", "Удостоверение", "Диплом", "Допуск", "Другой документ"];
  const fields = ["name", "profession", "city", "experience"];
  const example = {
    name: "Алексей Демо", profession: "Мастер инженерных систем", city: "Караганда",
    experience: "В учебном проекте оборудовал мастерскую: собрал перегородки, установил замки и проложил локальную сеть для рабочих мест.",
    services: [
      {category:"Строительство", title:"Монтаж перегородок", description:"Сборка каркаса и обшивка по чертежу.", price:""},
      {category:"Слесарные работы", title:"Ремонт замков", description:"Замена механизма и регулировка двери.", price:""},
      {category:"ИТ", title:"Настройка локальной сети", description:"Подключение рабочих мест и настройка маршрутизатора.", price:""},
    ],
    documents:[{kind:"Сертификат",title:"Монтаж слаботочных систем",issuer:"Учебная мастерская «Пример»",year:"2025"}],
  };
  const paths = {
    briefcase:"M3 8h18v12H3z M8 8V5h8v3 M3 13q9 5 18 0",
    "Строительство":"M3 11l9-8 9 8 M6 10v10h12V10 M10 20v-6h4v6",
    "Слесарные работы":"M14 4a6 6 0 0 0-7 7l-4 5a2 2 0 0 0 4 3l5-5a6 6 0 0 0 7-8l-4 4-3-3z",
    "ИТ":"M3 5h18v12H3z M12 17v3 M8 20h8",
    document:"M6 3h8l4 4v14H6z M14 3v5h4 M9 12h6 M9 16h5",
  };
  let state, mode = owner ? "owner" : "public", busy = false;
  let rowId = 0;

  function el(tag, text, css) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (css) node.className = css;
    return node;
  }
  function icon(name) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
    svg.setAttribute("viewBox","0 0 24 24"); svg.setAttribute("aria-hidden","true");
    for (const [key,value] of Object.entries({d:paths[name] || paths.briefcase,fill:"none",stroke:"currentColor","stroke-width":"1.6","stroke-linejoin":"round","stroke-linecap":"round"})) path.setAttribute(key,value);
    svg.append(path);
    return svg;
  }
  function button(text, action, css) {
    const b = el("button", text, css);
    b.type = "button"; b.addEventListener("click", () => { if (!busy) action(); });
    return b;
  }
  function message(where, text, error = false) {
    $(where).textContent = text;
    $(where).classList.toggle("error", error);
  }
  async function api(url, body) {
    const opts = body === undefined ? {cache:"no-store"} : {method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)};
    let res;
    try { res = await fetch(url, opts); }
    catch { throw new Error("Не удалось связаться с сервером. Проверьте соединение и повторите попытку."); }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(data.error || "Не удалось выполнить запрос. Повторите попытку.");
      err.status = res.status; throw err;
    }
    return data;
  }
  function entry(iconName, title) {
    const item = el("article", "", "entry");
    const symbol = el("span", "", "icon-box"), text = el("div");
    symbol.append(icon(iconName)); text.append(el("h3",title)); item.append(symbol,text);
    return {item, text};
  }
  function openMode(next) {
    mode = next;
    render();
    window.scrollTo(0,0);
    $("profile-name").focus({preventScroll:true});
  }
  function render() {
    const mine = mode === "owner";
    const p = mode === "example" ? example : state.profile;
    $("editor").hidden = true; $("reader").hidden = false;
    $("view-label").textContent = {owner:"Мой профиль",preview:"Предпросмотр",example:"Учебный пример",public:"Карточка специалиста"}[mode];
    $("profile-type").textContent = {owner:state.public_url ? "Профиль исполнителя · опубликован" : "Личный профиль исполнителя",preview:"Так увидит заказчик",example:"Учебный пример профиля",public:"Профиль исполнителя"}[mode];
    $("profile-name").textContent = p.name || "Профиль исполнителя";
    $("profile-name").tabIndex = -1;
    $("profession").textContent = p.profession || (mine ? "Расскажите заказчикам, какие работы вы выполняете и чем можете подтвердить опыт." : "");
    $("profession").hidden = !$("profession").textContent;
    $("city").textContent = p.city; $("city").hidden = !p.city;
    $("avatar").replaceChildren(p.name ? p.name.split(/\s+/u).slice(0,2).map(w=>Array.from(w)[0]).join("").toLocaleUpperCase("ru") : icon("briefcase"));
    const actions = $("identity-actions"); actions.replaceChildren();
    if (mine) {
      actions.append(button(state.version ? "Редактировать профиль" : "Заполнить профиль", () => edit()));
      if (!state.version) actions.append(button("Посмотреть пример", () => openMode("example"), "secondary"));
    } else if (owner) {
      actions.append(button("Вернуться в мой профиль", () => openMode("owner")));
    }
    $("new-service").hidden = !mine; $("new-document").hidden = !mine;
    const services = $("service-list"); services.replaceChildren();
    for (const category of Object.keys(categories)) {
      const group = p.services.filter(s => s.category === category);
      if (!group.length) continue;
      services.append(el("p", category, "group-name"));
      for (const s of group) {
        const {item, text} = entry(category,s.title);
        if (s.description) text.append(el("p",s.description,"item-desc"));
        if (s.price) text.append(el("p",s.price,"rate"));
        services.append(item);
      }
    }
    if (!p.services.length) services.append(el("p", mine ? "Добавьте первую услугу, например ремонт замков или настройку сети." : "Услуги ещё не указаны.", "empty"));
    $("experience-panel").hidden = !mine && !p.experience;
    $("experience-text").textContent = p.experience || "Здесь можно описать стаж, выполненные проекты и вашу роль в них.";
    const docs = $("document-list"); docs.replaceChildren();
    for (const d of p.documents) {
      const {item,text} = entry("document",d.title);
      text.append(el("p",[d.kind,d.issuer,d.year].filter(Boolean).join(" · "),"meta"));
      if (mine && d.file) {
        const link = el("a","Скачать " + state.files[d.file],"file-link");
        link.href = "/api/profile/files/" + d.file; text.append(link);
      }
      docs.append(item);
    }
    if (!p.documents.length) docs.append(el("p", mine ? "Добавьте удостоверение, диплом или сертификат к вашим услугам." : "Документы пока не указаны.", "empty"));
    $("sharing").hidden = !mine && mode !== "preview";
    const sharing = $("share-actions"); sharing.replaceChildren();
    if (mine) {
      $("share-info").textContent = state.public_url ? (state.publication_current ? "Карточка доступна по ссылке. Оригиналы файлов остаются в вашем кабинете." : "Есть сохранённые правки. По ссылке пока доступна предыдущая публикация.") : "Профиль видите только вы. Посмотрите, как будет выглядеть карточка по ссылке.";
      sharing.append(button("Предпросмотр", () => openMode("preview")));
      if (state.public_url) {
        const link = el("a","Открыть по ссылке","button");
        link.href = state.public_url; link.target = "_blank"; link.rel = "noopener";
        sharing.append(link,button("Скопировать ссылку", copyLink),button("Снять с публикации", () => publish(false),"text-button"));
      }
    } else if (mode === "preview") {
      $("share-info").textContent = "После публикации эти сведения сможет прочитать любой человек со ссылкой, в том числе заказчики в ваших комнатах. Файлы вложений останутся личными.";
      if (!p.name || !p.services.length) {
        $("share-info").textContent = "Для публикации укажите имя и добавьте хотя бы одну услугу.";
        sharing.append(button("Заполнить профиль", () => edit(), "primary"));
      } else if (!state.publication_current) {
        sharing.append(button(state.public_url ? "Обновить публикацию" : "Опубликовать по ссылке", () => publish(true), "primary"));
      }
    }
    message("reader-status","");
  }
  async function copyLink() {
    const address = new URL(state.public_url,location.origin).href;
    try { await navigator.clipboard.writeText(address); message("reader-status","Ссылка на профиль скопирована."); }
    catch {
      const field = el("input"); field.value = address; field.readOnly = true;
      field.setAttribute("aria-label","Ссылка на опубликованный профиль");
      $("share-actions").append(field); field.focus(); field.select();
    }
  }
  async function publish(enabled) {
    if (busy) return;
    busy = true;
    try {
      state = await api("/api/profile/publication",{version:state.version,publish:enabled});
      openMode("owner"); message("reader-status",enabled ? "Карточка опубликована." : "Публикация снята. Старая ссылка закрыта.");
    } catch (err) { message("reader-status",err.message,true); if(err.status===409) $("reader-status").append(" ",button("Обновить профиль",load)); }
    finally { busy=false; }
  }

  function field(parent, title, key, value, options = {}) {
    const label = el("label",title,options.wide ? "wide" : "");
    const input = el(options.choices ? "select" : options.textarea ? "textarea" : "input");
    input.name=key;
    if (options.choices) for (const choice of options.choices) input.add(new Option(choice, choice));
    if (options.limit) input.maxLength=options.limit;
    if (options.hint) input.placeholder=options.hint;
    input.required=Boolean(options.required); input.value=value || "";
    label.append(input); parent.append(label);
    return input;
  }
  function repeatRow(parent,title) {
    const row=el("fieldset","","repeat-row"), head=el("div","","row-heading"), grid=el("div","","fields");
    row.setAttribute("aria-label",title);
    head.append(el("h3",title),button("Убрать",()=>row.remove()));
    row.append(head,grid); parent.append(row);
    return {row,grid};
  }
  function addService(s = {}) {
    const {grid} = repeatRow($("service-fields"),"Услуга");
    const category=field(grid,"Направление","category",s.category || "Строительство",{choices:Object.keys(categories)});
    const title=field(grid,"Название услуги","title",s.title,{required:true,limit:120});
    const list=el("datalist"); list.id="service-options-"+(++rowId); title.setAttribute("list",list.id); grid.append(list);
    function suggest() {
      const values=categories[category.value];
      list.replaceChildren(...values.map(value=>new Option(value,value)));
      title.placeholder=values.length ? "Например, "+values[0].toLocaleLowerCase("ru") : "Название работы";
    }
    suggest(); category.onchange=suggest;
    field(grid,"Что входит в услугу","description",s.description,{textarea:true,wide:true,limit:500});
    field(grid,"Стоимость или формат расчёта","price",s.price,{wide:true,limit:80,hint:"Например, от 8 000 ₸ за выезд"});
    return category;
  }
  function addDocument(d={}) {
    const {row,grid}=repeatRow($("document-fields"),"Документ");
    const kind=field(grid,"Тип документа","kind",d.kind || kinds[0],{choices:kinds});
    field(grid,"Название документа","title",d.title,{required:true,limit:160,hint:"Например, монтаж слаботочных систем"});
    field(grid,"Кем выдан","issuer",d.issuer,{limit:140});
    const year=field(grid,"Год выдачи","year",d.year,{limit:4,hint:"2025"});
    year.inputMode="numeric"; year.pattern="[1-9][0-9]{3}";
    row.dataset.file=d.file || "";
    const label=el("label","Личный файл · PDF или PNG до 1 МиБ","wide"), input=el("input");
    input.type="file"; input.name="upload"; input.accept=".pdf,.png,application/pdf,image/png";
    label.append(input); grid.append(label);
    if (d.file) {
      const current=el("p","Вложение: "+state.files[d.file]+" ","meta wide");
      current.append(button("Убрать файл",()=>{row.dataset.file="";current.remove();},"file-action")); grid.append(current);
    }
    return kind;
  }
  function edit(section) {
    mode="edit"; $("reader").hidden=true; $("editor").hidden=false; $("view-label").textContent="Редактирование";
    message("edit-status",""); $("reload-profile").hidden=true;
    for (const name of fields) $("edit-"+name).value=state.profile[name];
    $("service-fields").replaceChildren(); $("document-fields").replaceChildren();
    state.profile.services.forEach(addService); state.profile.documents.forEach(addDocument);
    (section==="service" ? addService() : section==="document" ? addDocument() : $("edit-name")).focus();
  }
  function values(row,keys) {
    return Object.fromEntries(keys.map(k=>[k,row.elements.namedItem(k).value.trim()]));
  }
  async function attachment(file) {
    if (file.size>1024*1024) throw new Error("Размер файла превышает 1 МиБ.");
    const content_type = {pdf:"application/pdf",png:"image/png"}[file.name.split(".").pop().toLowerCase()];
    if (!content_type) throw new Error("Выберите файл PDF или PNG.");
    const encoded=await new Promise((resolve,reject)=>{
      const r=new FileReader(); r.onerror=()=>reject(new Error("Не удалось прочитать файл."));
      r.onload=()=>resolve(r.result.split(",")[1]); r.readAsDataURL(file);
    });
    return {name:file.name,content_type,data:encoded};
  }
  async function save(event) {
    event.preventDefault(); if (busy) return;
    busy=true; $("edit-fields").disabled=true; message("edit-status","Сохраняем профиль…");
    try {
      const p=Object.fromEntries(fields.map(k=>[k,$("edit-"+k).value.trim()]));
      p.services=Array.from($("service-fields").children,row=>values(row,["category","title","description","price"]));
      p.documents=[];
      for (const row of $("document-fields").children) {
        const doc=values(row,["kind","title","issuer","year"]), file=row.elements.namedItem("upload").files[0];
        doc.file=file ? await attachment(file) : row.dataset.file || null;
        p.documents.push(doc);
      }
      state=await api("/api/profile",{version:state.version,profile:p});
      openMode("owner"); message("reader-status","Профиль сохранён.");
    } catch (err) {
      message("edit-status",err.message,true); $("reload-profile").hidden=err.status!==409;
    } finally { $("edit-fields").disabled=false; busy=false; }
  }
  async function load() {
    $("retry").hidden=true; $("load-message").hidden=false;
    try {
      state=owner ? await api("/api/profile") : {profile:await api("/api"+location.pathname)};
      $("load-message").hidden=true; mode=owner ? "owner" : "public"; render();
    } catch(err) { $("load-message").textContent=err.message; $("retry").hidden=err.status===404; }
  }
  $("new-service").onclick=()=>{if (!busy) edit("service");}; $("new-document").onclick=()=>{if (!busy) edit("document");};
  $("append-service").onclick=()=>addService().focus(); $("append-document").onclick=()=>addDocument().focus();
  $("cancel-edit").onclick=()=>openMode("owner"); $("editor").onsubmit=save;
  $("reload-profile").onclick=load; $("retry").onclick=load;
  load();
})();
