/**
 * EN-словарь: GPT-мастерская (gpt).
 * Ключ — точный русский текст из UI; перевод — английский.
 */

const en: Record<string, string> = {
  // markdown-renderer
  "строка": "line",
  "строки": "lines",
  "строк": "lines",
  "Копировать код": "Copy code",

  // gpt-workspace: ошибки
  "Нет связи с сервером. Проверьте интернет и повторите.": "No connection to the server. Check your internet and try again.",
  "Модель сейчас недоступна, попробуйте чуть позже.": "The model is unavailable right now, please try again a bit later.",
  "Модель ответила ошибкой, попробуйте ещё раз.": "The model returned an error, please try again.",
  "Модель долго не отвечает, попробуйте ещё раз.": "The model is taking too long to respond, please try again.",
  "Не получилось получить ответ, попробуйте ещё раз.": "Could not get a response, please try again.",
  "Генерация остановлена": "Generation stopped",
  "Не получилось создать чат, попробуйте ещё раз.": "Could not create a chat, please try again.",
  "Не найден предыдущий запрос пользователя": "Previous user request not found",

  // gpt-workspace: стартовые подсказки (заголовки; тексты промтов не переводятся)
  "Сценарий для видео": "Video script",
  "Анализ Excel / данных": "Excel / data analysis",
  "Промпты для визуала": "Visual prompts",
  "Креативные концепты": "Creative concepts",

  // gpt-workspace: уведомления
  "Чат переименован": "Chat renamed",
  "Чат удален": "Chat deleted",
  "Прикреплено файлов: {n}": "Files attached: {n}",
  "Файл прикреплен": "File attached",
  "Вложение удалено": "Attachment removed",
  "Модель успешно изменена": "Model changed successfully",
  "Анализ запроса…": "Analyzing request…",
  "Генерация ответа…": "Generating response…",

  // gpt-workspace: сайдбар и шапка
  "Перетащите файлы сюда": "Drag files here",
  "Изображения, таблицы Excel, документы PDF/Word, скрипты": "Images, Excel spreadsheets, PDF/Word documents, scripts",
  "ИИ Чат": "AI Chat",
  "Создать новый диалог": "Create a new dialog",
  "Новый чат": "New chat",
  "Поиск диалогов...": "Search dialogs...",
  "Пока нет диалогов. Создайте новый чат!": "No dialogs yet. Create a new chat!",
  "Диалог": "Dialog",
  "Удалить этот чат?": "Delete this chat?",
  "Свернуть боковую панель": "Collapse sidebar",
  "Развернуть историю": "Expand history",
  "Новый диалог": "New dialog",
  "Выберите ИИ модель": "Select AI model",
  "Поиск по сообщениям…": "Search messages…",
  "совп.": "matches",
  "Закрыть поиск": "Close search",
  "Поиск сообщений в этом чате": "Search messages in this chat",
  "Автопрокрутка вниз включена": "Auto-scroll to bottom enabled",
  "Автопрокрутка вниз выключена": "Auto-scroll to bottom disabled",
  "Автоскролл активен (нажмите, чтобы отключить)": "Auto-scroll active (click to disable)",
  "Автоскролл отключен (нажмите, чтобы включить)": "Auto-scroll disabled (click to enable)",
  "Автоскролл:": "Auto-scroll:",
  "Вкл": "On",
  "Выкл": "Off",
  "Скачать все сгенерированные файлы архивом": "Download all generated files as archive",

  // gpt-workspace: пустое состояние и поиск
  "По запросу «{q}» ничего не найдено": "Nothing found for “{q}”",
  "Сбросить фильтр": "Reset filter",
  "Чем я могу помочь сегодня?": "How can I help you today?",
  "Свободный ИИ-чат для сценариев, идей, анализа Excel/PDF и генерации документов. Прикрепляйте файлы через скрепку или перетаскиванием.": "A free-form AI chat for scripts, ideas, Excel/PDF analysis and document generation. Attach files via the paperclip or drag and drop.",

  // gpt-workspace: сообщения и файлы
  "Нажмите, чтобы открыть изображение": "Click to open image",
  "Сгенерированные файлы (": "Generated files (",
  "Открыть полноразмерное изображение": "Open full-size image",
  "Скачать файл": "Download file",
  "Сгенерировать ответ заново": "Regenerate response",
  "Регенерировать": "Regenerate",
  "Скопировать текст ответа": "Copy response text",
  "Редактировать запрос": "Edit prompt",
  "Копировать запрос": "Copy prompt",
  "сек": "sec",
  "Печатает ответ…": "Typing response…",
  "Прошло:": "Elapsed:",
  "Прокрутить к последнему сообщению": "Scroll to last message",
  "Вниз": "Down",

  // gpt-workspace: вложения и ввод
  "Открыть просмотр": "Open preview",
  "Удалить вложение": "Remove attachment",
  "Спросите что угодно или перетащите файл (Enter — отправить, Shift+Enter — перенос строки)...": "Ask anything or drag a file here (Enter — send, Shift+Enter — new line)...",
  "Прикрепить файлы (картинки, Excel, PDF, Word, скрипты)": "Attach files (images, Excel, PDF, Word, scripts)",
  "Прикрепить": "Attach",
  "Shift+Enter для переноса": "Shift+Enter for new line",
  "Остановить генерацию": "Stop generation",
  "Отправить сообщение": "Send message",

  // gpt-workspace: просмотр изображения
  "Открыть в новой вкладке": "Open in new tab",
  "В новой вкладке": "In new tab",
  "Скачать изображение": "Download image",
};

export default en;
