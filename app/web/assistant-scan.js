"use strict";
(() => {
  let workflow;
  function attach() {
    const mount = document.getElementById("assistant-scan-mount");
    if (!mount || workflow || !window.KepilDikWorkflow) return;
    mount.innerHTML = `
      <details id="ascan-panel" class="assistant-scan">
        <summary id="ascan-toggle" title="Работа с документом">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="m8.5 13.5 7-7a2.1 2.1 0 0 1 3 3l-9 9a4.2 4.2 0 0 1-6-6L13 3a5.7 5.7 0 0 1 8 8l-9.5 9.5"/></svg>
          Документ
        </summary>
        <section class="assistant-scan-body" aria-label="Личная работа с документом">
          <h3>Документ для предложения</h3>
          <p>PDF до 5 страниц, PNG или JPEG. Размер файла до 5 МиБ. Скан распознаётся на сервере платформы.</p>
          <div class="assistant-scan-actions">
            <label class="assistant-scan-picker">Выбрать файл<input id="ascan-file" type="file" accept=".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg"></label>
            <label class="assistant-scan-picker">Снять фото<input id="ascan-camera" type="file" accept="image/jpeg,image/png" capture="environment"></label>
          </div>
          <div class="assistant-scan-chip" id="ascan-chip" hidden>
            <span id="ascan-filename"></span><button type="button" id="ascan-remove" aria-label="Убрать выбранный файл">Убрать</button>
          </div>
          <div class="assistant-scan-actions">
            <label class="assistant-scan-language">Язык скана
              <select id="ascan-language"><option value="ru">Русский</option><option value="kk">Қазақша</option><option value="en">English</option></select>
            </label>
            <button type="button" id="ascan-scan" disabled>Распознать</button>
          </div>
          <label class="assistant-scan-source">Текст для предложения
            <textarea id="ascan-source" rows="4" placeholder="Проверьте текст скана или напишите задание сюда." aria-describedby="ascan-source-help ascan-scope"></textarea>
          </label>
          <p id="ascan-source-help">Можно выделить нужный фрагмент. Вторая сторона увидит условия после сохранения предложения.</p>
          <p id="ascan-scope"></p>
          <div class="assistant-scan-actions">
            <button id="ascan-subject" type="button" disabled>Добавить в предмет</button>
            <button id="ascan-insert" type="button">Взять предложения сторон</button>
          </div>
          <p id="ascan-provider"></p>
          <button type="button" id="ascan-generate" class="assistant-scan-primary" disabled>Подготовить AI-проект</button>
          <p id="ascan-note" role="status" aria-live="polite"></p>
          <div id="ascan-preview" hidden><h4>Предпросмотр предложения</h4><div id="ascan-result"></div>
            <button id="ascan-use" type="button" class="assistant-scan-primary" disabled>Перенести проект в мою форму</button>
          </div>
        </section>
      </details>`;
    workflow = window.KepilDikWorkflow.mount("ascan");
  }
  document.addEventListener("bot-chat-ready", attach);
  document.addEventListener("assistant-show-scan", event => {
    attach();
    if (!workflow) return;
    const panel = document.getElementById("ascan-panel");
    panel.open = true;
    const text = event.detail?.source;
    if (typeof text === "string" && text.trim()) {
      event.detail.accepted = workflow.addText(text.trim());
      document.getElementById("ascan-source").focus();
    } else {
      document.getElementById("ascan-toggle").focus();
    }
    panel.scrollIntoView({block:"nearest"});
  });
  attach();
})();
