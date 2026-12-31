/**
 * EN-словарь namespace «misc».
 *
 * Общие строки (кнопки, повторяющиеся подписи) и статусы из
 * `src/lib/format-labels.ts` — их можно использовать из любого namespace:
 *   t(formatProjectStatus(status))
 *   t(formatRunStatus(status))
 *   t(formatNodeCategory(category))
 *   t(formatHeroMode(mode))
 *
 * ОБЩИЙ namespace: сюда дописывают только действительно общие ключи; если
 * ключ уже есть — не дублируйте его в своём файле с другим переводом.
 * Подробности — README.md.
 */
const en: Record<string, string> = {
  /* Общие действия/подписи */
  "Закрыть": "Close",
  "Отмена": "Cancel",
  "Сохранить": "Save",
  "Удалить": "Delete",
  "Копировать": "Copy",
  "Поиск": "Search",
  "Ошибка": "Error",
  "Готово": "Done",
  "Повторить": "Retry",
  "Загрузка…": "Loading…",
  "Открыть": "Open",
  "Применить": "Apply",
  "Сбросить": "Reset",
  "Да": "Yes",
  "Нет": "No",
  "Назад": "Back",
  "Далее": "Next",
  "Подробнее": "Details",
  "Изменить": "Edit",
  "Добавить": "Add",
  "Создать": "Create",
  "Переименовать": "Rename",
  "Очередь": "Queue",
  "Проекты": "Projects",
  "Профиль": "Profile",
  "Настройки": "Settings",
  "нет ключа": "no key",
  "Выйти": "Log out",
  "Войти": "Log in",
  "Регистрация": "Sign up",

  /* Статусы проекта (formatProjectStatus) */
  "новый": "new",
  "сценарий": "script",
  "сценарий готов": "script ready",
  "закадровый текст": "voiceover script",
  "закадровый текст готов": "voiceover script ready",
  "разбивка": "breakdown",
  "кадры готовы": "frames ready",
  "сцены (агенты)": "scenes (agents)",
  "агенты сцен готовы": "scene agents ready",
  "сборка сцен": "scene assembly",
  "сцены готовы": "scenes ready",
  "персонажи": "characters",
  "персонажи готовы": "characters ready",
  "предметы": "items",
  "предметы готовы": "items ready",
  "промты картинок": "image prompts",
  "промты картинок готовы": "image prompts ready",
  "картинки": "images",
  "картинки готовы": "images ready",
  "промты анимации": "animation prompts",
  "промты анимации готовы": "animation prompts ready",
  "видео": "video",
  "видео готово": "videos ready",
  "озвучка": "voiceover",
  "озвучка готова": "voiceover ready",
  "сборка": "assembly",
  "собрано": "assembled",
  "публикация": "publishing",
  "опубликовано": "published",
  "пауза": "paused",

  /* Статусы запусков/нод (formatRunStatus) */
  "ожидает": "pending",
  "в очереди": "queued",
  "работает": "running",
  "ждёт проверки": "awaiting review",
  "готово": "done",
  "завершён": "completed",
  "пропущен": "skipped",
  "отменён": "cancelled",

  /* Категории нод (formatNodeCategory) */
  "планирование": "planning",
  "объекты": "objects",
  "дополнение Excel": "Excel enrichment",
  "медиа": "media",
  "аудио": "audio",
  "проверка": "check",

  /* Режимы персонажа (formatHeroMode) */
  "авто": "auto",
  "с персонажем": "with character",
  "без персонажа": "without character",

  /* Панели rail (PanelShell/StatusPill) */
  "демо-данные": "demo data",
  "успешно": "success",
  "ошибка": "error",

  /* Переключатель языка (LangSwitch) */
  "Язык интерфейса": "Interface language",
};

export default en;
