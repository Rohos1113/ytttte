/**
 * EN-словарь namespace «prompts».
 *
 * Промты/редактор: всплывающие каталоги, модалки, тосты.
 *
 * Ключ = русский исходный текст из компонента, значение = английский перевод.
 * Плейсхолдеры `{name}` должны совпадать с ключом. Подробности — README.md.
 */
const en: Record<string, string> = {
  "{label} — открыть промт": "{label} — open prompt",
  "Активный промт": "Active prompt",
  "Введите текст системного промта или инструкции...": "Enter the system prompt text or instructions...",
  "Выбери промт слева.": "Select a prompt on the left.",
  "Герой (reference)": "Hero (reference)",
  "Загрузить .md": "Upload .md",
  "Заменить текст этого промта содержимым файла": "Replace this prompt's text with the file content",
  "Изображение для этого промта ещё не сгенерировано": "No image has been generated for this prompt yet",
  "Имя файла промта:": "Prompt file name:",
  "Кадр {n}": "Frame {n}",
  "Каталог промтов ноды": "Node prompt catalog",
  "Настройки ноды": "Node settings",
  "Не сохранилось: {error}": "Failed to save: {error}",
  "Не удалось прочитать файл": "Failed to read the file",
  "Новый промт": "New prompt",
  "Описание": "Description",
  "Оригинал": "Original",
  "Поиск по промтам, описанию, тексту…": "Search prompts, descriptions, text…",
  "Промт": "Prompt",
  "Промт «{key}» сохранён": "Prompt “{key}” saved",
  "Промт «{name}» создан": "Prompt “{name}” created",
  "Промт · {n} симв.": "Prompt · {n} chars",
  "Промт агента": "Agent prompt",
  "Промт ноды": "Node prompt",
  "Промт скопирован": "Prompt copied",
  "Прочее": "Other",
  "Пустой промт": "Empty prompt",
  "Разбивка слов": "Word split",
  "След. →": "Next →",
  "Создать или настроить промпт с помощью ИИ-Агента": "Create or configure a prompt with the AI agent",
  "Создать новый промпт или загрузить .md файл": "Create a new prompt or upload a .md file",
  "Сохранение…": "Saving…",
  "Сохранить и выбрать": "Save and select",
  "Текст промта:": "Prompt text:",
  "Укажите имя файла промта": "Specify a prompt file name",
  "Улучшить с ИИ": "Improve with AI",
  "Шаблоны для ChatGPT-шагов. Подставляются в каждый шаг через переменные. Изменения применяются к новым проектам — старые остаются на своих snapshot'ах.": "Templates for ChatGPT steps. They are substituted into each step via variables. Changes apply to new projects — old ones keep their snapshots.",
  "← Пред.": "← Prev.",
};

export default en;
