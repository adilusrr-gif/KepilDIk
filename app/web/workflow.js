"use strict";
(() => {
  if (!isRoom) return;

  const formats = {pdf:"application/pdf", png:"image/png", jpg:"image/jpeg", jpeg:"image/jpeg"};
  function mediaType(file) {
    const type = !file.type || file.type === "application/octet-stream"
      ? formats[file.name.split(".").pop().toLowerCase()] : file.type;
    if (!Object.values(formats).includes(type)) throw new Error("Выберите PDF, PNG или JPEG.");
    if (!file.size || file.size > 5 * 1024 * 1024) throw new Error("Выберите непустой файл размером до 5 МиБ.");
    return type;
  }

  async function recognize(file, language) {
    const contentType = mediaType(file);
    const encoded = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.split(",")[1]);
      reader.onerror = () => reject(new Error("Не удалось прочитать файл."));
      reader.readAsDataURL(file);
    });
    return api(apiPath + "/workflow/scan", "POST", {attachment:{
      name:file.name, content_type:contentType, data:encoded, language
    }});
  }

  function containsPassage(current, passage) {
    return ("\n\n" + current.trim() + "\n\n").includes("\n\n" + passage + "\n\n");
  }

  function mount(prefix) {
    const control = name => $(prefix + "-" + name);
    const source = control("source"), status = control("note"), subjectAction = control("subject");
    const fileInput = control("file"), camera = control("camera"), language = control("language");
    let provider = null, working = false, file = null, preview = null, attempt = null, scannedLanguage = null;

    function selectedText() {
      if (subjectAction && source.selectionStart !== source.selectionEnd)
        return source.value.slice(source.selectionStart, source.selectionEnd).trim();
      return source.value.trim();
    }
    function update() {
      control("scan").disabled = working || !file || language.value === scannedLanguage;
      const length = selectedText().length;
      control("generate").disabled = working || !state || !provider?.available || length < 5 || length > 16000;
      control("use").disabled = working || !preview || preview.version !== state?.version;
      control("insert").disabled = working || !state;
      for (const field of [source, fileInput, camera, language]) field.disabled = working;
      if (subjectAction) {
        subjectAction.disabled = working || !state || !length;
        control("remove").disabled = working;
        control("chip").hidden = !file;
        control("filename").textContent = file ? file.name + " · " + Math.ceil(file.size / 1024).toLocaleString("ru-RU") + " КиБ" : "";
        control("scope").textContent = source.selectionStart !== source.selectionEnd
          ? "Для переноса или AI выбрано символов: " + length + "." : "";
      }
    }
    function resetPreview() {
      preview = null;
      attempt = null;
      control("preview").hidden = true;
      update();
    }
    async function loadProvider() {
      if (!control("panel").open) return;
      try {
        provider = await api(apiPath + "/workflow/provider");
        control("provider").textContent = provider.available
          ? "При подготовке AI-проекта проверенный текст получит " + provider.label + "."
          : (provider.reason || "На сервере не подключён API.") + " Текст можно перенести вручную.";
      } catch (error) { provider = null; control("provider").textContent = error.message; }
      update();
    }
    control("panel").addEventListener("toggle", loadProvider);
    document.addEventListener("room-state-changed", update);
    source.addEventListener("input", resetPreview);
    // A textarea keeps its selection when the action button receives focus.
    if (subjectAction) {
      source.addEventListener("select", update);
      source.addEventListener("selectionchange", update);
    }
    function clearFile() {
      file = null; scannedLanguage = null;
      fileInput.value = ""; camera.value = "";
      update();
    }
    for (const input of [fileInput, camera]) {
      input.onchange = () => {
        const next = input.files[0];
        if (!next) return;
        try {
          mediaType(next);
          file = next; scannedLanguage = null;
          (input === fileInput ? camera : fileInput).value = "";
          status.textContent = subjectAction ? "" : next.name;
        } catch (error) {
          clearFile(); status.textContent = error.message;
        }
        update();
      };
    }
    language.onchange = update;
    if (subjectAction) control("remove").onclick = () => {
      clearFile();
      status.textContent = source.value.trim() ? "Файл убран. Текст в поле сохранён." : "Файл убран.";
      fileInput.focus();
    };

    function appendSource(text, keepLongScan = false) {
      // DOM textareas normalize Windows OCR line endings to LF.
      text = text.replace(/\r\n?/g, "\n");
      if (containsPassage(source.value, text)) return false;
      const combined = [source.value.trim(), text].filter(Boolean).join("\n\n");
      if (!keepLongScan && combined.length > 16000) throw new Error("Материалы превысили 16 000 символов. Выберите нужный фрагмент или сократите текст.");
      source.value = combined;
      resetPreview();
      return true;
    }
    control("scan").onclick = async () => {
      if (working || !file || language.value === scannedLanguage) return;
      working = true; update(); status.textContent = "Распознаём документ…";
      try {
        const result = await recognize(file, language.value);
        const text = result.text.trim();
        if (!text) throw new Error("Текст не найден. Проверьте резкость фото.");
        const added = appendSource(text, true);
        scannedLanguage = language.value;
        status.textContent = added
          ? "Обработано страниц: " + result.pages + ". Проверьте числа и условия в тексте."
          : "Такой текст уже добавлен.";
        if (source.value.length > 16000) status.textContent += subjectAction
          ? " Для AI выделите фрагмент до 16 000 символов." : " Для AI сократите текст до 16 000 символов.";
        if (!subjectAction) clearFile();
      } catch (error) { status.textContent = error.message; }
      finally { working = false; update(); }
    };
    control("insert").onclick = () => {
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
        const added = appendSource(pieces.join("\n\n"));
        status.textContent = added ? "Исходные предложения добавлены. Проверьте текст." : "Эти предложения уже есть в тексте.";
      } catch (error) { status.textContent = error.message; }
    };
    function showResult(data) {
      const result = control("result");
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
      control("preview").hidden = false;
    }
    control("generate").onclick = async () => {
      if (working || !provider?.available || !state) return;
      const version = state.version, text = selectedText();
      if (text.length < 5 || text.length > 16000) { status.textContent = "Выберите от 5 до 16 000 символов."; return; }
      const input = {version, source:text, provider:provider.id};
      const signature = JSON.stringify(input);
      if (attempt?.signature !== signature) {
        preview = null;
        control("preview").hidden = true;
        const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2,"0")).join("");
        attempt = {signature, id};
      }
      working = true; update(); status.textContent = "AI составляет проект…";
      try {
        preview = await api(apiPath + "/workflow/generate", "POST", {...input, request_id:attempt.id});
        showResult(preview); status.textContent = "Сверьте условия с цитатами из вашего документа.";
      } catch (error) { status.textContent = error.message; if (error.status === 409) await loadProvider(); }
      finally { working = false; update(); }
    };
    function canEdit() {
      if (state && !busy && !blocked) return true;
      status.textContent = "Сначала сверьте текущую редакцию предложения.";
      return false;
    }
    function showOffer(message) {
      flagDirty();
      note("form-note", message);
      const dialog = control("panel").closest("dialog");
      if (dialog?.open) dialog.close();
      $("subject").focus();
    }
    control("use").onclick = () => {
      if (!canEdit() || !preview || preview.version !== state.version) {
        status.textContent = "Сначала сверьте текущую редакцию предложения."; return;
      }
      if ((dirty || (subjectAction && hasContent(readForm()))) && !window.confirm("Заменить текущие поля вашего предложения проверенным AI-проектом?")) return;
      writeForm(preview.form);
      status.textContent = "Проект перенесён в форму. Проверьте и сохраните своё предложение.";
      showOffer(status.textContent);
    };
    if (subjectAction) subjectAction.onclick = () => {
      if (!canEdit()) return;
      const addition = selectedText(), subject = $("subject"), current = subject.value.trim();
      if (!addition) return;
      if (containsPassage(current, addition)) {
        status.textContent = "Этот фрагмент уже есть в предмете."; return;
      }
      const combined = [current, addition].filter(Boolean).join("\n\n");
      if (combined.length > 2000) {
        status.textContent = "В предмете договора допускается до 2 000 символов. Выделите нужный фрагмент текста."; return;
      }
      subject.value = combined;
      showOffer("Текст добавлен в предмет. Проверьте и сохраните своё предложение.");
    };
    update();
    return {
      addText(text) {
        if (working) { status.textContent = "Дождитесь завершения текущей операции."; return false; }
        try {
          const added = appendSource(text);
          status.textContent = added ? "Текст добавлен. Проверьте его перед использованием." : "Такой текст уже добавлен.";
          return true;
        } catch (error) { status.textContent = error.message; return false; }
      }
    };
  }

  window.KepilDikWorkflow = {mount};
  mount("wf");
})();
