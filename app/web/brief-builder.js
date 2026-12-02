/* Draft suggestions are editable by both participants. All amounts are whole KZT. */
(() => {
  const definitions = [
    {
      id: "cards", label: "Карточки товаров", quantityLabel: "Количество карточек", unit: "шт.",
      work: "Карточка товара", service: "Подготовка карточек товаров",
      acceptance: "Для каждой карточки переданы PNG 1200×1200 и редактируемый исходник Figma. Название и артикул соответствуют переданному списку товаров."
    },
    {
      id: "screens", label: "Дизайн экранов", quantityLabel: "Количество экранов", unit: "экран",
      work: "Макет экрана", service: "Разработка макетов интерфейса",
      acceptance: "Для каждого экрана передан редактируемый макет Figma с названием из согласованного списка и вариантами для ширины 390 и 1440 пикселей."
    },
    {
      id: "photos", label: "Предметная съёмка", quantityLabel: "Количество готовых кадров", unit: "кадр",
      work: "Обработанная фотография", service: "Предметная фотосъёмка",
      acceptance: "Для каждого кадра передан файл JPEG не менее 2000 пикселей по длинной стороне. Артикул товара указан в имени файла."
    }
  ];

  function build({ template, project, quantity, rate }) {
    const type = definitions.find(item => item.id === template);
    const name = typeof project === "string" ? project.trim() : "";
    if (!type || !name || name.length > 120) throw new Error("Выберите вид работ и введите название проекта до 120 символов.");
    if (!Number.isSafeInteger(quantity) || quantity <= 0 || !Number.isSafeInteger(rate) || rate <= 0 || !Number.isSafeInteger(quantity * rate)) {
      throw new Error("Укажите количество и ставку целыми положительными числами.");
    }
    return {
      subject: type.service + " для проекта «" + name + "»", currency: "KZT",
      items: [{ name: type.work, quantity, unit: type.unit, rate, acceptance: type.acceptance }]
    };
  }

  window.BriefBuilder = { templates: definitions.map(({id, label, quantityLabel, unit}) => ({id, label, quantityLabel, unit})), build };
})();
