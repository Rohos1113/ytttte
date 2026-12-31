/**
 * Форматтеры раздела «Расходы»: деньги, кредиты, единицы измерения и подписи
 * видов расхода. Деньги — себестоимость в USD, списания — в кредитах.
 *
 * Локаль и перевод подписей приходят снаружи (`useAdminFormat()` в
 * `admin-kit.tsx`): здесь нет React-хуков, только фабрика форматтеров.
 */

import type { Locale, TFunction } from "@/i18n";

/** Числовое ядро, привязанное к текущей локали. */
export type CostCore = {
  locale: Locale;
  number: (value: number, options?: Intl.NumberFormatOptions) => string;
  num: (n?: number | null) => string;
};

export type CostFormatters = {
  /** Доллары: 2 знака; у малых сумм — 4 (или 6 у совсем копеечных), чтобы не было нулей. */
  usdCost: (n?: number | null) => string;
  /**
   * Себестоимость строки отчёта. Если ВСЕ вызовы строки без цены — прочерк:
   * `$0,00` здесь читается как «бесплатно», а это ложь (цена неизвестна).
   */
  usdRow: (usd?: number | null, calls?: number | null, unpriced?: number | null) => string;
  /** Цена из прайса: null — «нет цены», а не ноль. */
  price: (n?: number | null) => string;
  /** Кредиты: всегда 2 знака после запятой. */
  credits: (n?: number | null) => string;
  /** Микрокредиты — точное целое (для подсказок). */
  micro: (n?: number | null) => string;
  /** Единицы вызова: «12 сек», «3 шт». Ноль без единицы — прочерк. */
  units: (units?: number | null, unit?: string | null) => string;
  /** Подпись вида расхода; неизвестный вид остаётся как есть. */
  kind: (kind?: string | null) => string;
};

const UNIT_LABELS: Record<string, string> = {
  second: "сек",
  seconds: "сек",
  minute: "мин",
  minute_second: "мин:сек",
  item: "шт",
  items: "шт",
  image: "картинка",
  call: "вызов",
  calls: "вызов",
  token: "токен",
  tokens: "токен",
  request: "запрос",
  char: "символ",
  character: "символ",
  megapixel: "Мпикс",
};

const KIND_LABELS: Record<string, string> = {
  video: "Видео",
  image: "Картинки",
  llm: "LLM",
  audio: "Аудио",
  music: "Музыка",
  transcript: "Транскрипт",
};

/** Виды для фильтра: контракт перечисляет video/image/llm, медиа-леджер пишет ещё audio/music. */
export const KIND_OPTIONS: { v: string; t: string }[] = [
  { v: "", t: "Все" },
  { v: "video", t: "Видео" },
  { v: "image", t: "Картинки" },
  { v: "audio", t: "Аудио" },
  { v: "llm", t: "LLM" },
];

export const createCostFormatters = (core: CostCore, t: TFunction): CostFormatters => {
  const usdCost = (n?: number | null): string => {
    const v = n ?? 0;
    if (!Number.isFinite(v)) return "—";
    const digits = v === 0 ? 2 : Math.abs(v) < 0.01 ? 6 : Math.abs(v) < 1 ? 4 : 2;
    return `$${core.number(v, { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
  };

  const usdRow = (usd?: number | null, calls?: number | null, unpriced?: number | null): string => {
    const total = calls ?? 0;
    const unknown = unpriced ?? 0;
    if (total > 0 && unknown >= total && !usd) return "—";
    return usdCost(usd);
  };

  const price = (n?: number | null): string => (n === null || n === undefined ? "—" : usdCost(n));

  const credits = (n?: number | null): string =>
    core.number(n ?? 0, { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  const micro = (n?: number | null): string => core.num(n ?? 0);

  const units = (value?: number | null, unit?: string | null): string => {
    const v = value ?? 0;
    if (v === 0) return "—";
    const label = unit ? t(UNIT_LABELS[unit] ?? unit) : "";
    return `${core.num(v)}${label ? " " + label : ""}`;
  };

  const kind = (k?: string | null): string => (k ? t(KIND_LABELS[k] ?? k) : "—");

  return { usdCost, usdRow, price, credits, micro, units, kind };
};

const isoDay = (d: Date): string => {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
};

/** Период «последние N дней» в ISO-датах (как ждут ручки: YYYY-MM-DD). */
export const costPeriod = (days: number): { from: string; to: string } => {
  const to = new Date();
  const from = new Date();
  from.setDate(from.getDate() - Math.max(0, days - 1));
  return { from: isoDay(from), to: isoDay(to) };
};

/** Короткая дата для подписи столбца: 2026-10-22 → 10-22. */
export const shortDay = (day?: string | null): string => (day && day.length >= 10 ? day.slice(5) : day || "—");
