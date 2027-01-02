/**
 * EN-переводы строк секции тарифов на /home.
 *
 * Ключ — русский исходный текст из `lib/pricing.ts` (name, note, base, perks);
 * значение — английский перевод из main `web/src/i18n/en/home.ts`.
 * Сами `PLANS` остаются русским источником данных: перевод применяется при
 * рендере, поэтому RU-поведение и данные для других экранов не меняются.
 */
const HOME_PRICING_EN: Record<string, string> = {
  // ── Названия планов ────────────────────────────────────────────────────────
  "Проба": "Trial",
  "Старт": "Start",
  "Про": "Pro",
  "Мастерская": "Workshop",
  "Мануфактура": "Manufactory",
  "Завод": "Factory",
  "Конвейер": "Conveyor",

  // ── Notes планов ───────────────────────────────────────────────────────────
  "попробовать формат": "try the format",
  "первые ролики": "your first videos",
  "серия роликов": "a series of videos",
  "свой канал на потоке": "your own channel on autopilot",
  "несколько каналов": "several channels",
  "сеть каналов и команда": "a channel network and a team",
  "максимальный масштаб": "maximum scale",

  // ── Базы для «Everything in {base}» ────────────────────────────────────────
  "Мастерской": "Workshop",
  "Мануфактуры": "Manufactory",
  "Завода": "Factory",

  // ── Perks factory-планов ───────────────────────────────────────────────────
  "Ассистент-оркестратор": "Orchestrator assistant",
  "Шаблоны пайплайнов": "Pipeline templates",
  "HTML-отчёты": "HTML reports",
  "Библиотека промтов с рейтингами": "Prompt library with ratings",
  "Расписания и автозапуск серий": "Schedules and auto-starting series",
  "Маскот-оркестратор": "Mascot orchestrator",
  "Брендовые стили и персонажи": "Brand styles and characters",
  "Бэкапы проектов": "Project backups",
  "Мультиагенты": "Multi-agents",
  "Командный доступ с ролями": "Team access with roles",
  "Приоритетная очередь генерации": "Priority generation queue",
  "Аналитика": "Analytics",
  "Автопубликация": "Auto-publishing",
  "Интеграция собственных механик": "Integration of your own mechanics",
  "Приоритетная поддержка": "Priority support",
  "Интеграция собственных API": "Integration of your own APIs",
  "Экспорт без брендинга VIA": "Export without VIA branding",
  "Приоритетная поддержка 24/7": "24/7 priority support",
};

/** Английский текст для русского ключа; для RU и неизвестных ключей — исходник. */
export function homeText(locale: string, text: string): string {
  return locale === "en" ? (HOME_PRICING_EN[text] ?? text) : text;
}

/** Для статической проверки полноты словаря. */
export const HOME_PRICING_EN_KEYS = Object.keys(HOME_PRICING_EN);
