"use strict";
(() => {
  if (!isRoom) return;
  const source = $("wf-source"), status = $("wf-note");
  let provider = null, working = false, file = null, preview = null, attempt = null;

  function update() {
    $("wf-scan").disabled = working || !file;
    const sourceLength = source.value.trim().length;
    $("wf-generate").disabled = working || !state || !provider?.available || sourceLength < 5 || sourceLength > 16000;
    $("wf-use").disabled = working || !preview || preview.version !== state?.version;
    $("wf-insert").disabled = working || !state;
    for (const id of ["wf-source", "wf-file", "wf-camera", "wf-language"]) $(id).disabled = working;
  }
  function resetPreview() {
    preview = null;
    attempt = null;
    $("wf-preview").hidden = true;
    update();
  }
  async function loadProvider() {
    if (!$("wf-panel").open) return;
    try {
      provider = (await api(apiPath + "/manager")).provider;
      $("wf-provider").textContent = provider.available
        ? "При генерации текст из поля выше будет отправлен в " + provider.label + ". Фото и PDF обрабатываются на сервере приложения."
        : (provider.reason || "На сервере не подключён API.") + " Распознанный текст можно использовать вручную.";
    } catch (error) { provider = null; $("wf-provider").textContent = error.message; }
    update();
  }
  $("wf-panel").addEventListener("toggle", loadProvider);
  document.addEventListener("room-state-changed", update);
  source.addEventListener("input", resetPreview);
  for (const id of ["wf-file", "wf-camera"]) {
    $(id).onchange = () => {
      file = $(id).files[0] || null;
      $(id === "wf-file" ? "wf-camera" : "wf-file").value = "";
      status.textContent = file?.name || "";
      update();
    };
  }
  function appendSource(text) {
    const combined = [source.value.trim(), text].filter(Boolean).join("\n\n");
    if (combined.length > 16000) throw new Error("Материалы превысили 16 000 символов. Выберите нужные страницы или сократите текст.");
    source.value = combined;
    resetPreview();
  }
  $("wf-scan").onclick = async () => {
    if (!file) return;
    working = true; update(); status.textContent = "Распознаём документ…";
    try {
      if (file.size > 5 * 1024 * 1024) throw new Error("Выберите документ размером до 5 МиБ.");
      const encoded = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(",")[1]);
        reader.onerror = () => reject(new Error("Не удалось прочитать файл."));
        reader.readAsDataURL(file);
      });
      const contentType = file.type || ({pdf:"application/pdf", png:"image/png", jpg:"image/jpeg", jpeg:"image/jpeg"})[file.name.split(".").pop().toLowerCase()];
      const result = await api(apiPath + "/workflow/scan", "POST", {attachment:{
        name:file.name, content_type:contentType, data:encoded, language:$("wf-language").value
      }});
      const text = result.text.trim();
      if (!text) throw new Error("Текст не найден. Проверьте резкость фото.");
      if ((source.value + text).length + 2 > 16000) {
        // Keep the original full transcription available to select and shorten manually.
        source.value = [source.value.trim(), text].filter(Boolean).join("\n\n");
        resetPreview();
        status.textContent = "Текст распознан. Для генерации сократите его до 16 000 символов.";
      } else {
        appendSource(text);
        status.textContent = "Обработано страниц: " + result.pages + ". Проверьте числа и выделите нужные условия перед генерацией.";
      }
      file = null; $("wf-file").value = ""; $("wf-camera").value = "";
    } catch (error) { status.textContent = error.message; }
    finally { working = false; update(); }
  };
  $("wf-insert").onclick = () => {
    try {
      const pieces = [];
      for (const role of ["customer","contractor"]) {
        const form = state[role];
        if (!form.subject && !form.items.length) continue;
        const lines = form.items.map(item => [item.name,
          item.quantity == null ? "" : item.quantity + " " + item.unit,
          item.rate == null ? "" : "ставка за единицу " + item.rate + " тенге",
          item.acceptance].filter(Boolean).join(". "));
        pieces.push([role === "customer" ? "Предложение заказчика" : "Предложение исполнителя",
          form.subject, ...lines].filter(Boolean).join("\n"));
      }
      if (!pieces.length) throw new Error("В комнате пока нет сохранённых предложений. Опишите задание или загрузите документ.");
      appendSource(pieces.join("\n\n")); status.textContent = "Исходные предложения добавлены. Проверьте текст.";
    } catch (error) { status.textContent = error.message; }
  };
  function showResult(data) {
    const result = $("wf-result");
    result.replaceChildren(el("p", data.form.subject || "Уточните предмет договора"));
    if (data.subject_quote) result.append(el("blockquote", data.subject_quote));
    let total = 0n, priced = 0;
    data.form.items.forEach((item, i) => {
      const subtotal = item.quantity == null || item.rate == null ? null : item.quantity * item.rate;
      if (subtotal != null) { total += BigInt(subtotal); priced++; }
      result.append(el("h4", item.name || "Без названия"), el("p",
        [item.quantity ?? "Количество уточняется", item.unit, "·", item.rate == null ? "Ставка уточняется" : money(item.rate) + " за единицу",
         subtotal == null ? "" : "= " + money(subtotal)].filter(Boolean).join(" ")),
        el("p", item.acceptance || "Критерий приёмки нужно дополнить."), el("blockquote", data.quotes[i]));
    });
    if (priced && priced === data.form.items.length) result.append(el("strong", "Итого по проекту — " + money(total)));
    if (data.questions.length) {
      result.append(el("h4", "Что уточнить")); const list = el("ul");
      for (const question of data.questions) list.append(el("li", question));
      result.append(list);
    }
    $("wf-preview").hidden = false;
  }
  $("wf-generate").onclick = async () => {
    if (!provider?.available || !state) return;
    const version = state.version, text = source.value.trim();
    if (text.length > 16000) { status.textContent = "Выберите до 16 000 символов исходного текста."; return; }
    const input = {version, source:text, provider:provider.id};
    const signature = JSON.stringify(input);
    if (attempt?.signature !== signature) attempt = {signature, id:Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2,"0")).join("")};
    working = true; update(); status.textContent = "AI составляет проект…";
    try {
      preview = await api(apiPath + "/workflow/generate", "POST", {...input, request_id:attempt.id});
      showResult(preview); status.textContent = "Сверьте условия с цитатами из вашего документа.";
    } catch (error) { status.textContent = error.message; if (error.status === 409) await loadProvider(); }
    finally { working = false; update(); }
  };
  $("wf-use").onclick = () => {
    if (!preview || preview.version !== state?.version || busy || blocked) {
      status.textContent = "Сначала сверьте текущую редакцию предложения."; return;
    }
    if (dirty && !window.confirm("Заменить несохранённые поля вашего предложения этим проектом?")) return;
    writeForm(preview.form); flagDirty(); $("subject").focus();
    status.textContent = "Проект перенесён в форму. Проверьте и сохраните своё предложение.";
  };
})();
