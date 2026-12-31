/**
 * EN-словарь: оболочка студии, инспектор и боковые панели (studio-extra).
 * Ключ — точный русский текст из UI; перевод — английский.
 */

const en: Record<string, string> = {
  /* components/studio/studio-workspace.tsx */
  "Сначала выберите проект": "Select a project first",
  "Выберите ноду на канвасе": "Select a node on the canvas",
  "У ноды «Тема» нет файловых промтов": "The “Topic” node has no file prompts",
  "Промт добавлен в схему ноды": "Prompt added to the node schema",
  "Сценарий нельзя удалить — он обязателен первым в каждой ноде":
    "The script cannot be deleted — it is required first in every node",
  "Промт удалён": "Prompt deleted",
  "Нода отключена — включите её в настройках ноды":
    "The node is disabled — enable it in the node settings",
  "Запущен: {node}": "Started: {node}",
  "У этой ноды нет шага для запуска": "This node has no step to run",
  "Запущен начисто: {node}": "Started from scratch: {node}",
  "Перезапущен: {node}": "Restarted: {node}",
  "Перезапущен начисто: {node}": "Restarted from scratch: {node}",
  "Нода скопирована": "Node copied",
  "Нода отключена": "Node disabled",
  "Нода включена": "Node enabled",
  "Связи ноды откреплены": "Node links detached",
  "Карточка уже обработана — можно посмотреть решение":
    "The card is already processed — you can view the decision",
  "Ручная проверка: сначала завершите шаг — затем одобрите результат, как в Telegram":
    "Manual check: finish the step first, then approve the result, as in Telegram",
  "{node}-промты.txt": "{node}-prompts.txt",
  "Промты скачаны": "Prompts downloaded",

  /* components/studio/voice-cast-panel.tsx */
  "Эмоция, записанная в данных сцены": "Emotion recorded in the scene data",
  "{name} — открыть референс": "{name} — open reference",
  "реплика": "line",
  "реплик": "lines",
  "голос утверждён": "voice approved",
  "не утверждён": "not approved",
  "Снять": "Revoke",
  "Утвердить": "Approve",
  "{n} репл.": "{n} lines",
  "Все голоса утверждены — можно запускать ноду «Озвучка»":
    "All voices approved — you can now run the “Voiceover” node",
  "Голос утверждён": "Voice approved",
  "Утверждение снято": "Approval revoked",
  "Голос выбран": "Voice selected",
  "Читаю реплики и персонажей…": "Reading lines and characters…",
  "Не удалось загрузить персонажей: {error}": "Failed to load characters: {error}",
  "Реплики по персонажам": "Lines by character",
  "В сценах проекта пока нет речи. Шаг «Озвучка» озвучит обычный закадровый текст.":
    "There is no speech in the project scenes yet. The “Voiceover” step will voice the regular voiceover text.",
  "{frames} сцен с речью · {lines} реплик · {speakers} персонажей":
    "{frames} scenes with speech · {lines} lines · {speakers} characters",
  "Все голоса утверждены": "All voices approved",
  "Утверждено {approved} из {total}": "Approved {approved} of {total}",
  "Пока голоса не утверждены у всех говорящих, шаг «Озвучка» не стартует: иначе реплики озвучились бы голосом проекта.":
    "Until all speakers’ voices are approved, the “Voiceover” step will not start: otherwise the lines would be voiced with the project voice.",
  "Свернуть реплики": "Collapse lines",
  "Реплики ({n}) — показать": "Lines ({n}) — show",

  /* components/studio/excel-gpt-settings-panel.tsx */
  "Агент: {fileName}": "Agent: {fileName}",
  "Свой агент сброшен": "Custom agent reset",
  "Параметры проверки и аудита": "Check and audit parameters",
  "Отчёт check_report.txt пишется после запуска ▶.":
    "The check_report.txt report is written after starting ▶.",
  "Отключить проверку": "Disable check",
  "Автоисправление (Чинить)": "Auto-fix (Fix)",
  "Только отчёт (Без записи)": "Report only (No writing)",
  "Просмотр промпта проверки": "View check prompt",
  "Откуда брать критерии проверки:": "Where to get check criteria:",
  "Активный мастер-промт ноды выше по стрелке":
    "Active master prompt of the upstream node",
  "Промпт источника (выше по стрелке)": "Source prompt (upstream)",
  "Свой .txt/.md или встроенный агент": "Custom .txt/.md or built-in agent",
  "Готовый агент проверки": "Ready-made check agent",
  "Файл:": "File:",
  "Встроенный:": "Built-in:",
  "Загрузить .txt / .md": "Upload .txt / .md",
  "Просмотр агента": "View agent",
  "Нет входящих стрелок с промптами": "No incoming arrows with prompts",
  "Шаблон формата отчёта GPT": "GPT report format template",
  "(свой)": "(custom)",
  "(стандартный)": "(standard)",
  "Формат отчёта сохранён": "Report format saved",
  "Формат сброшен к дефолту": "Format reset to default",
  "Дефолт": "Default",
  "Читаю файл…": "Reading file…",

  /* components/studio/asset-tray.tsx */
  "Редактирование доступно для кадров с привязкой к БД":
    "Editing is available for frames linked to the DB",
  "Сохранено": "Saved",
  "Нет ожидающих проверок для этого типа": "No pending checks for this type",
  "Файлов пока нет — запустите соответствующий шаг пайплайна.":
    "No files yet — run the corresponding pipeline step.",
  "Закадровый текст или описание": "Voiceover text or description",
  "Нет описания": "No description",
  "Удаление файла — через папку проекта": "Delete the file via the project folder",
  "Лист пуст или ещё не заполнен.": "The sheet is empty or not filled in yet.",

  /* components/inspector/streams-panel.tsx */
  "Параллель проектов: {n}": "Project parallelism: {n}",
  "Потоки по умолчанию: {n}": "Default streams: {n}",
  "Нет проекта": "No project",
  "Потоки генерации: 0 (без генерации)": "Generation streams: 0 (generation off)",
  "Потоки генерации (проект): {n}": "Generation streams (project): {n}",
  "Потоки проверки: 0": "Check streams: 0",
  "Потоки проверки (проект): {n}": "Check streams (project): {n}",
  "Потоки генерации": "Generation streams",
  "Проекты — для всех, картинки и проверка — для текущего.":
    "Projects are for all; images and checks are for the current project.",
  "Параллель проектов": "Project parallelism",
  "занято {busy}/{total}": "busy {busy}/{total}",
  "Максимум одновременно выполняемых шагов. В каждом проекте — одна активная нода.":
    "Maximum steps running at the same time. Each project has one active node.",
  "Картинки + Видео": "Images + Video",
  "Общий максимум одновременно создаваемых картинок и видео в этом проекте. 0 — генерация выключена.":
    "Shared maximum of images and videos being created at the same time in this project. 0 — generation off.",
  "Текстовые модели": "Text models",
  "Параллельных проверок кадров (0–10).": "Parallel frame checks (0–10).",
  "Выберите проект слева, чтобы настроить потоки генерации.":
    "Select a project on the left to configure generation streams.",

  /* components/inspector/inspector.tsx */
  "Инспектор": "Inspector",
  "Выбери проект слева, чтобы увидеть детали.":
    "Select a project on the left to see details.",
  "Открыть ноду": "Open node",
  "Тема:": "Topic:",
  "Slug скопирован в буфер": "Slug copied to clipboard",
  "Кликните, чтобы скопировать slug": "Click to copy the slug",
  "Статус": "Status",
  "Главный герой": "Main character",
  "Обновлён": "Updated",
  "+{n} ещё — открыть все": "+{n} more — open all",
  "Тип": "Type",
  "Ключ": "Key",

  /* components/inspector/mass-factory-panel.tsx */
  "Новый список ({count} тем) применится после текущего видео":
    "The new list ({count} topics) will apply after the current video",
  "Список обновлён: {count} тем": "List updated: {count} topics",
  "Очередь: {count} тем": "Queue: {count} topics",
  "Excel: {count} тем. {hint}": "Excel: {count} topics. {hint}",
  "Запущено видео #{id}. В очереди: {queue}, осталось: {remaining}":
    "Video #{id} started. In queue: {queue}, remaining: {remaining}",
  "Фабрика видео": "Video factory",
  "1) Excel тем → 2) Запустить очередь. После git pull перезапустите backend (stop-backend.cmd → STUDIO.cmd).":
    "1) Excel topics → 2) Start the queue. After git pull, restart the backend (stop-backend.cmd → STUDIO.cmd).",
  "Excel тем": "Excel topics",
  "Запустить очередь": "Start queue",
  "Файл: {name} · {count} тем": "File: {name} · {count} topics",
  "· очередь активна": "· queue active",
  "…ещё {n}": "…and {n} more",
  "Дочерних проектов: {total} · готово: {done}":
    "Child projects: {total} · done: {done}",

  /* components/inspector/project-settings.tsx */
  "Настройки пайплайна": "Pipeline settings",
  "Контроль шагов — только ИИ. Автопродвижение — тумблер сверху справа, рядом с генерацией. Потоки — блок выше.":
    "Step control is AI-only. Auto-advance is the toggle at the top right, next to generation. Streams are the block above.",
  "Автопродвижение вкл": "Auto-advance on",
  "Автопродвижение выкл": "Auto-advance off",
  "Автозапуск шагов": "Auto-start steps",
  "Авто-переход к следующей ноде": "Auto-advance to the next node",
  "Остановка после завершения шага": "Stop after the step finishes",

  /* components/inspector/topic-editor.tsx */
  "Тема ролика сохранена": "Video topic saved",
  "Тема задаёт направление, смысл и сюжет всего ролика.":
    "The topic sets the direction, meaning and plot of the entire video.",
  "Например:": "For example:",
  "«Полет в космос: от первого спутника до марсианских баз» или подробное описание вашей идеи.":
    "“Space flight: from the first satellite to Mars bases” or a detailed description of your idea.",
  "Например: Полет в космос": "For example: Space flight",
  "Сохранить тему": "Save topic",

  /* components/inspector/generation-models-panel.tsx */
  "Сейчас:": "Now:",
  "Картинки: {name}": "Images: {name}",
  "Видео: {name}": "Videos: {name}",
  "Модели генерации": "Generation models",
  "Шаги картинок и видео этого проекта берут модель отсюда. Смена сразу пишется в проект.":
    "The image and video steps of this project take the model from here. A change is written to the project immediately.",

  /* components/inspector/outsee-gen-panel.tsx */
  "глобально · Фото / Видео / Аудио": "globally · Photo / Video / Audio",
  "сайт": "site",
  "Настройки и история общие для Studio (не привязаны к проекту). В проекте сейчас:":
    "Settings and history are shared for Studio (not tied to a project). Currently in the project:",
  "Открыть генерацию": "Open generation",

  /* components/panels/left-top/storage-panel.tsx */
  "Промты и тексты": "Prompts and texts",
  "Готовые": "Done",
  "Размеры: {error}": "Sizes: {error}",
  "Экспорт: {error}": "Export: {error}",
  "Не удалось оценить кэш": "Failed to estimate cache",
  "Кэш очищен: освобождено {size}": "Cache cleared: {size} freed",
  "Очистка не удалась": "Cleanup failed",
  "Пересчитать": "Recalculate",
  "Проекты занимают": "Projects take",
  "из доступных {size}": "of {size} available",
  "Файлов": "Files",
  "Свободно {drive}": "Free on {drive}",
  "По типам": "By type",
  "Поиск проекта": "Search project",
  "Крупные": "Large",
  "Не удалось загрузить: {error}": "Failed to load: {error}",
  "Открыть проект": "Open project",
  "Удалить временные файлы на": "Delete temporary files of",
  "(освободит {pct}% занятого места)": "(frees {pct}% of used space)",
  "? Результаты проектов не трогаются.": "? Project results are not touched.",
  "Временных файлов и кэша нет (0 Б). Очистка не требуется.":
    "No temporary files or cache (0 B). No cleanup needed.",
  "Архив готов ({size}):": "Archive ready ({size}):",
  "Очистить кэш": "Clear cache",
  "Выберите проект в списке": "Select a project from the list",
  "Архивирую…": "Archiving…",
  "Экспорт архива": "Export archive",

  /* components/panels/left-bottom/payouts-panel.tsx */
  "Карта": "Card",
  "СБП": "SBP",
  "Продажи нод в каталоге": "Catalog node sales",
  "12 продаж": "12 sales",
  "Продажи промтов": "Prompt sales",
  "31 продажа": "31 sales",
  "Рефералы (10%)": "Referrals (10%)",
  "7 человек": "7 people",
  "Доступно": "Available",
  "В холде": "On hold",
  "Выплачено": "Paid out",
  "Минимум к выводу: {amount}": "Minimum payout: {amount}",
  "Запросить выплату": "Request payout",
  "Реквизиты": "Payment details",
  "верифицировано": "verified",
  "Источники дохода": "Income sources",
  "История выплат": "Payout history",
  "Выплат ещё не было": "No payouts yet",
};

export default en;
