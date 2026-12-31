/**
 * EN-словарь namespace «sidebar».
 *
 * Сайдбар проектов (project-sidebar.tsx).
 *
 * Ключ = русский исходный текст из компонента, значение = английский перевод.
 * Пример: "Сохранить": "Save",
 * Плейсхолдеры `{name}` должны совпадать с ключом. Подробности — README.md.
 */
const en: Record<string, string> = {
  // ── Результаты операций (тосты/подтверждения) ────────────────────────────
  "Проект удалён": "Project deleted",
  "Не получилось удалить: {error}": "Could not delete: {error}",
  "Дочерний проект создан: {name}": "Child project created: {name}",
  "Не удалось сохранить порядок: {error}": "Could not save the order: {error}",
  "Папка «{name}» создана": "Folder “{name}” created",
  "Папка удалена": "Folder deleted",
  "Не получилось удалить папку: {error}": "Could not delete the folder: {error}",
  "Проект снят с очереди": "Project removed from the queue",

  // ── Бейджи проекта ───────────────────────────────────────────────────────
  "шаблон": "template",
  "{n} доч.": "{n} sub.",
  "доч. {n}": "sub. {n}",

  // ── Заголовок и счётчик ──────────────────────────────────────────────────
  "Проекты": "Projects",
  "проект": "project",
  "проекта": "projects",
  "проектов": "projects",
  "все": "all",
  "мои": "mine",
  "Новый проект": "New project",
  "Новая папка": "New folder",
  "Скрыть панель": "Hide panel",

  // ── Создание папки, поиск, фильтр ───────────────────────────────────────
  "Название папки…": "Folder name…",
  "Поиск проектов…": "Search projects…",
  "Мои проекты": "My projects",
  "Все проекты": "All projects",
  "Ничего не найдено.": "Nothing found.",
  "Пока ни одного проекта.": "No projects yet.",

  // ── Папки и drag&drop ────────────────────────────────────────────────────
  "Перетащить папку": "Drag folder",
  "Выбрать папку для новых проектов": "Select folder for new projects",
  "{n} {project} переместится в корень списка (папка не удаляет проекты).": "{n} {project} will move to the root of the list (deleting a folder does not delete projects).",
  "Удалить папку «{name}»?": "Delete folder “{name}”?",
  "Удалить папку": "Delete folder",
  "Перетащите проект сюда": "Drag a project here",

  // ── Строка проекта и меню действий ───────────────────────────────────────
  "Текущий шаг": "Current step",
  "Действия с проектом": "Project actions",
  "Очередь": "Queue",
  "Действия": "Actions",
  "Снять из очереди ({n}{detail})": "Remove from queue ({n}{detail})",
  "Добавить в очередь генерации": "Add to generation queue",
  "Удалить проект «{name}»?": "Delete project “{name}”?",
  "Удалить": "Delete",
  "Переименовать": "Rename",
  "Дочерний проект": "Child project",
  "Создан": "Created",
  "Использован": "Used",
  "Режиссёрский монтаж (v2)": "Director's cut (v2)",
  "Классический пайплайн (v1)": "Classic pipeline (v1)",

  // ── Короткие причины простоя очереди ────────────────────────────────────
  "стоп": "stopped",
  "нет ИИ": "no AI",
  "ждёт": "waiting",

  // ── Диалог очереди генерации ─────────────────────────────────────────────
  "Проект в очереди": "Project queued",
  "Проект в очереди (#{pos})": "Project queued (#{pos})",
  "Включите режим ИИ (auto_mode) для проекта": "Enable AI mode (auto_mode) for the project",
  "Очередь генерации": "Generation queue",
  "Проект": "Project",
  "— до какой ноды выполнить работу?": "— which node should the work run up to?",
  "Выберите цель прогона": "Choose the run target",
  "Выполнить проект полностью": "Run the entire project",
  "До публикации или конца пайплайна": "Up to publishing or the end of the pipeline",
  "Или до ноды (включительно)": "Or up to a node (inclusive)",
  "Нужен включённый режим ИИ. HITL-точки при auto_mode проходятся автоматически.": "AI mode must be enabled. HITL checkpoints are passed automatically in auto_mode.",

  // ── Ручка изменения ширины сайдбара ──────────────────────────────────────
  "Потяните, чтобы изменить ширину панели": "Drag to resize the panel",

  // ── Мастер нового проекта (new-project-wizard.tsx) ───────────────────────
  "Название, механика и стартовая группа. Режим закрепляется за проектом при создании.":
    "Name, pipeline mode and start group. The mode is fixed for the project on creation.",
  "Название проекта": "Project name",
  "Например: Киберпанк: Хроники мегаполиса": "e.g. Cyberpunk: Chronicles of the Megacity",
  "Механика": "Pipeline mode",
  "Механика проекта": "Project pipeline mode",
  "Классика": "Classic",
  "Линейный конвейер: идея → сценарий → раскадровка → кадры.": "Linear pipeline: idea → script → storyboard → frames.",
  "Режиссёрский монтаж": "Director's cut",
  "Сцены, смысловые биты, дубли и монтажная доска.": "Scenes, story beats, takes and the editing board.",
  "Стартовая группа нод": "Start node group",
  "загрузка…": "loading…",
  "необязательно": "optional",
  "Без группы": "No group",
  "Создать проект с базовым канвасом механики": "Create a project with the default canvas for the mode",
  "{n} нод": "{n} nodes",
  "Для механики {mode} совместимых групп нет — проект можно создать без группы.":
    "No compatible groups for {mode} — you can create the project without a group.",
  "Не удалось загрузить группы: {error}": "Could not load groups: {error}",
  "Отмена": "Cancel",
  "Создание...": "Creating...",
  "Создать и вставить группу": "Create and insert group",
  "Создать проект": "Create project",
  "Проект «{name}» создан, группа «{group}» вставлена": "Project “{name}” created, group “{group}” inserted",
  "Проект «{name}» создан": "Project “{name}” created",
};

export default en;
