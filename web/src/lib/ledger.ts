/**
 * Леджер кредитов: контракт, подписи и классификация для интерфейса.
 *
 * Единственный источник истины по деньгам — проводки `credit_entries`, которые
 * отдаёт `GET /api/billing/ledger` (см. app/web/routers/billing.py). История
 * «Оплаты» строится от леджера; `usage-history` остаётся только для оценки
 * расходов по вызовам и никогда не выдаётся за фактические списания.
 *
 * Модуль намеренно без импортов: его гоняют unit-тесты через
 * `node --experimental-strip-types --test`, а также используют панель «Оплата»
 * и админка.
 */

/** Виды проводок леджера (реальные kind из CreditEntry). */
export type LedgerKind = "settle" | "topup" | "promo" | "refund" | "release" | "adjust";

export const LEDGER_KINDS: LedgerKind[] = ["settle", "topup", "promo", "refund", "release", "adjust"];

/** Человеческие подписи проводок. Старые/админские kind оставлены для чужих источников. */
export const LEDGER_KIND_RU: Record<string, string> = {
  topup: "Пополнение",
  settle: "Списание",
  promo: "Бонус",
  release: "Резерв снят",
  refund: "Возврат",
  adjust: "Корректировка",
  // запасные варианты: kind из старых админских данных / других касс
  accrual: "Начисление",
  debit: "Списание",
  subscription: "Подписка",
  adjustment: "Корректировка",
  reset: "Обнуление",
};

export function ledgerKindLabel(kind: string | null | undefined): string {
  const k = String(kind ?? "")
    .trim()
    .toLowerCase();
  if (!k) return "Операция";
  return LEDGER_KIND_RU[k] ?? k;
}

/** Ответ /api/billing/ledger — проводка. `delta_credits` приходит БЕЗ знака. */
export interface LedgerEntry {
  id: string | number;
  kind: string;
  delta_micro: number;
  delta_credits: string;
  memo: string | null;
  project_id: number | null;
  project_title: string | null;
  step_code: string | null;
  ref_table: string | null;
  created_at: string;
  balance_after_micro?: number | null;
  status?: string | null;
  ref_ids?: unknown[];
}

/** Сводка по ВСЕМ записям, подходящим под фильтр (не только по странице). */
export interface LedgerSummary {
  /** Нетто-списания: −Σ delta по settle/refund/adjust. */
  spent_micro: number;
  spent_credits: string;
  topup_micro: number;
  topup_credits: string;
  promo_micro: number;
  promo_credits: string;
  released_micro: number;
  released_credits: string;
  balance_micro: number;
  balance_credits: string;
  held_micro: number;
  held_credits: string;
}

export interface LedgerResponse {
  enabled: boolean;
  unlimited: boolean;
  entries: LedgerEntry[];
  total: number;
  limit: number;
  offset: number;
  summary: LedgerSummary;
}

/* ─────────────────────────── группы и чипсы ─────────────────────────── */

export type LedgerGroup = "spend" | "topup" | "bonus" | "returns" | "not_charged" | "other";

export type LedgerChip = "all" | "spend" | "topup" | "bonus" | "returns" | "not_charged";

export interface ChipDef {
  id: LedgerChip;
  label: string;
  /** kind для серверного фильтра; пусто — без фильтра. */
  kinds: string[];
}

/**
 * Чипсы истории. «Списания» — только settle: release/refund/bonus/ошибки туда не
 * попадают, даже если у них отрицательный знак. Возвраты, снятые резервы и
 * ручные корректировки — в отдельной группе.
 */
export const LEDGER_CHIPS: ChipDef[] = [
  { id: "all", label: "Все", kinds: [] },
  { id: "spend", label: "Списания", kinds: ["settle"] },
  { id: "topup", label: "Пополнения", kinds: ["topup"] },
  { id: "bonus", label: "Бонусы", kinds: ["promo"] },
  { id: "returns", label: "Возвраты и резервы", kinds: ["refund", "release", "adjust"] },
];

/** Fallback-история (старый usage-history): там есть «не списано» — ошибки, free, release. */
export const FALLBACK_CHIPS: ChipDef[] = [
  ...LEDGER_CHIPS,
  { id: "not_charged", label: "Не списано", kinds: [] },
];

export const USAGE_CHIPS: { id: "all" | "spend" | "not_charged" | "bonus"; label: string }[] = [
  { id: "all", label: "Все" },
  { id: "spend", label: "Списания" },
  { id: "not_charged", label: "Не списано" },
  { id: "bonus", label: "Бонусы" },
];

/** kind → группа для проводки леджера. */
export function ledgerGroup(kind: string | null | undefined): LedgerGroup {
  switch (
    String(kind ?? "")
      .trim()
      .toLowerCase()
  ) {
    case "settle":
    case "debit":
    case "charge":
      return "spend";
    case "topup":
    case "accrual":
    case "subscription":
      return "topup";
    case "promo":
    case "bonus":
      return "bonus";
    case "release":
    case "refund":
    case "adjust":
    case "adjustment":
      return "returns";
    default:
      return "other";
  }
}

/** Фильтр чипса для проводки леджера. */
export function ledgerEntryMatchesChip(
  entry: Pick<LedgerEntry, "kind">,
  chip: LedgerChip,
): boolean {
  if (chip === "all") return true;
  const group = ledgerGroup(entry.kind);
  if (chip === "not_charged") return group === "not_charged";
  return group === chip;
}

/** Серверный `kind` для чипса: один kind или CSV (контракт ledger принимает CSV). */
export function chipServerKind(chip: LedgerChip): string | undefined {
  const found = LEDGER_CHIPS.find((c) => c.id === chip) ?? FALLBACK_CHIPS.find((c) => c.id === chip);
  if (!found || found.kinds.length === 0) return undefined;
  return found.kinds.join(",");
}

/* ─────────────────────────── форматирование ─────────────────────────── */

const norm = (s: unknown): string => String(s ?? "").trim().toLowerCase();

function num(v: unknown, fallback = 0): number {
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : fallback;
}

/** Число кредитов из micro: целое — без дробной части, иначе до 2 знаков. */
export function creditsFromMicro(micro: number | null | undefined): string {
  if (micro == null || !Number.isFinite(Number(micro))) return "0";
  const v = Number(micro) / 1_000_000;
  if (Math.abs(v - Math.round(v)) < 1e-9) return String(Math.round(v));
  return v
    .toFixed(2)
    .replace(/0+$/, "")
    .replace(/\.$/, "")
    .replace(".", ",");
}

/** Абсолютная сумма строкой: знак несёт delta_micro, строку только чистим. */
export function absCreditsText(raw: string | null | undefined, micro?: number | null): string {
  const cleaned = String(raw ?? "")
    .trim()
    .replace(/^[+\-−]\s*/, "")
    .replace(/\s+/g, "");
  if (cleaned && /^\d+(?:[.,]\d+)?$/.test(cleaned)) return cleaned;
  if (micro != null && Number.isFinite(Number(micro))) return creditsFromMicro(Math.abs(Number(micro)));
  return "0";
}

export function signedAmountText(sign: 1 | 0 | -1, abs: string): string {
  if (sign === 0) return "0";
  return `${sign > 0 ? "+" : "−"}${abs}`;
}

/** Дата и время в МСК: бэкенд отдаёт ISO (UTC или с зоной); без зоны считаем UTC. */
export function mskParts(iso: string | null | undefined, locale: "ru" | "en" = "ru"): { day: string; time: string } {
  if (!iso) return { day: "—", time: "" };
  const raw = String(iso).trim();
  if (!raw) return { day: "—", time: "" };
  const normalized = !raw.endsWith("Z") && !/[+-]\d{2}:?\d{2}$/.test(raw) ? `${raw}Z` : raw;
  const d = new Date(normalized);
  if (Number.isNaN(d.getTime())) return { day: "—", time: "" };
  try {
    const tag = locale === "en" ? "en-US" : "ru-RU";
    const day = new Intl.DateTimeFormat(
      tag,
      locale === "en"
        ? { timeZone: "Europe/Moscow", day: "numeric", month: "short" }
        : { timeZone: "Europe/Moscow", day: "2-digit", month: "2-digit" },
    ).format(d);
    const time = new Intl.DateTimeFormat(tag, {
      timeZone: "Europe/Moscow",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(d);
    return { day, time };
  } catch {
    const p = (n: number) => String(n).padStart(2, "0");
    return {
      day: locale === "en" ? `${p(d.getUTCMonth() + 1)}/${p(d.getUTCDate())}` : `${p(d.getUTCDate())}.${p(d.getUTCMonth() + 1)}`,
      time: `${p(d.getUTCHours())}:${p(d.getUTCMinutes())}`,
    };
  }
}

const REF_TABLE_RU: Record<string, string> = {
  crypto_invoices: "Крипто-пополнение",
  coupons: "Купон",
  coupon: "Купон",
  studio_users: "Стартовый баланс",
  "llm_calls+media_calls": "Шаги конвейера",
  create_generations: "Генерации (Create)",
  media_calls: "Генерации",
  admin: "Начисление администратором",
  admin_users: "Начисление администратором",
};

/** Человеческий источник проводки по ref_table. */
export function ledgerSourceLabel(refTable: string | null | undefined): string {
  const rt = norm(refTable);
  if (!rt) return "";
  if (REF_TABLE_RU[rt]) return REF_TABLE_RU[rt];
  if (rt.includes("llm_calls") && rt.includes("media_calls")) return "Шаги конвейера";
  if (rt.includes("llm_calls")) return "Текстовые вызовы";
  if (rt.includes("media_calls")) return "Генерации";
  if (rt.includes("crypto")) return "Крипто-пополнение";
  return rt;
}

/* ─────────────────────────── строка истории ─────────────────────────── */

export type RowTone = "ok" | "warn" | "bad" | "muted";

/** Универсальная строка истории для панели «Оплата» (леджер и fallback). */
export interface HistoryRow {
  key: string;
  kind: string;
  group: LedgerGroup;
  title: string;
  subtitle: string;
  day: string;
  time: string;
  amount: string;
  sign: 1 | 0 | -1;
  /** Полная подпись статуса (идёт в tooltip и тесты). */
  statusText: string;
  /** Короткая подпись для пилюли в узкой панели. */
  statusShort: string;
  tone: RowTone;
  /** Причина классификации fallback-строки (для фильтра «Возвраты и резервы»). */
  reason?: string;
  tooltip?: string;
}

function entryStatus(entry: Pick<LedgerEntry, "kind" | "status" | "delta_micro">): { text: string; tone: RowTone } {
  const kind = norm(entry.kind);
  const st = norm(entry.status);
  if (st === "failed" || st === "error" || st === "canceled" || st === "cancelled") {
    return { text: "ошибка", tone: "bad" };
  }
  if (st === "pending" || st === "held" || st === "waiting") return { text: "ожидает", tone: "warn" };
  const sign = Math.sign(num(entry.delta_micro));
  switch (kind) {
    case "settle":
      return { text: sign < 0 ? "списано" : "проводка", tone: sign < 0 ? "ok" : "muted" };
    case "topup":
      return { text: "зачислено", tone: "ok" };
    case "promo":
      return { text: "бесплатно", tone: "muted" };
    case "release":
      return { text: "не списано", tone: "muted" };
    case "refund":
      return { text: "возвращено", tone: "ok" };
    case "adjust":
      return { text: "корректировка", tone: "muted" };
    default:
      return { text: "операция", tone: "muted" };
  }
}

function joinParts(parts: string[]): string {
  return parts.filter((p) => p.trim().length > 0).join(" · ");
}

function buildSubtitle(entry: Pick<LedgerEntry, "project_title" | "step_code" | "ref_table" | "memo" | "balance_after_micro">): string {
  const parts: string[] = [];
  const project = String(entry.project_title ?? "").trim();
  if (project) parts.push(project);
  const step = String(entry.step_code ?? "").trim();
  if (step) parts.push(`шаг ${step}`);
  const src = ledgerSourceLabel(entry.ref_table);
  if (src) parts.push(src);
  const memo = String(entry.memo ?? "").trim();
  if (memo) {
    const low = memo.toLowerCase();
    const duplicate = parts.some((p) => low.includes(p.toLowerCase())) || (step ? low.includes(step.toLowerCase()) : false);
    if (!duplicate) parts.push(memo);
  }
  if (entry.balance_after_micro != null && Number.isFinite(Number(entry.balance_after_micro))) {
    parts.push(`остаток после ${creditsFromMicro(entry.balance_after_micro)} кр`);
  }
  return joinParts(parts);
}

/** Проводка леджера → строка истории. Сумма и знак — из delta_micro (delta_credits без знака). */
export function ledgerEntryToRow(entry: LedgerEntry, locale: "ru" | "en" = "ru"): HistoryRow {
  const delta = num(entry.delta_micro);
  const sign: 1 | 0 | -1 = delta > 0 ? 1 : delta < 0 ? -1 : 0;
  const abs = absCreditsText(entry.delta_credits, delta);
  const { day, time } = mskParts(entry.created_at, locale);
  const status = entryStatus(entry);
  const subtitle = buildSubtitle(entry);
  return {
    key: `ledger:${entry.id}`,
    kind: entry.kind,
    group: ledgerGroup(entry.kind),
    title: ledgerKindLabel(entry.kind),
    subtitle,
    day,
    time,
    amount: signedAmountText(sign, abs),
    sign,
    statusText: status.text,
    statusShort: status.text,
    tone: status.tone,
    tooltip: [ledgerKindLabel(entry.kind), subtitle].filter(Boolean).join(" · "),
  };
}

/* ─────────────────────────── fallback: usage-history ─────────────────────────── */

/** Строка usage-history (как её отдаёт сервер сейчас или отдаст после правок). */
export interface UsageRowLike {
  id: string | number;
  created_at?: string | null;
  kind?: string | null;
  model?: string | null;
  provider?: string | null;
  description?: string | null;
  units_label?: string | null;
  credits_delta?: string | null;
  credits_delta_micro?: number | null;
  cost_usd?: number | null;
  status?: string | null;
  /** Расширения, которые может добавить бэкенд: явная классификация вызова. */
  charged?: boolean | null;
  charge_reason?: string | null;
  free?: boolean | null;
}

export interface UsageClass {
  group: LedgerGroup;
  /** Причина классификации — идёт в подпись статуса. */
  reason: "spend" | "free" | "error" | "released" | "unpriced" | "owner" | "zero" | "topup" | "other";
}

const CALL_KINDS = new Set(["llm", "image", "video", "audio", "music", "transcript", "text"]);

function usageCredits(row: UsageRowLike): number {
  if (row.credits_delta_micro != null && Number.isFinite(Number(row.credits_delta_micro))) {
    return Number(row.credits_delta_micro) / 1_000_000;
  }
  const raw = String(row.credits_delta ?? "")
    .replace(/\s+/g, "")
    .replace(",", ".")
    .replace("−", "-");
  const n = Number(raw);
  return Number.isFinite(n) ? n : 0;
}

/**
 * Классификация вызова из usage-history. Ключевое правило: отрицательный знак
 * сам по себе НЕ делает строку списанием — ошибка, бесплатный шаг, снятый
 * резерв и вызов без цены не списаны и в «Списания» не попадают.
 */
export function usageRowClass(row: UsageRowLike): UsageClass {
  const kind = norm(row.kind);
  const reason = norm(row.charge_reason);
  const status = norm(row.status);
  const credits = usageCredits(row);

  if (kind === "topup" || kind === "accrual" || kind === "subscription") return { group: "topup", reason: "topup" };
  if (kind === "promo" || kind === "bonus") return { group: "bonus", reason: "free" };
  if (kind === "release") return { group: "not_charged", reason: "released" };
  if (kind === "refund" || kind === "adjust" || kind === "adjustment") return { group: "returns", reason: "other" };
  if (kind === "settle" || kind === "debit") return { group: "spend", reason: "spend" };

  const explicitFree =
    row.charged === false && /free|promo|bonus/.test(reason) ? true : row.free === true || reason === "free_tier" || reason === "free";
  if (explicitFree) return { group: "bonus", reason: "free" };
  if (/releas|cancel/.test(reason) || (/releas|cancel/.test(status) && !CALL_KINDS.has(kind))) {
    return { group: "not_charged", reason: "released" };
  }
  if (row.charged === false || reason.startsWith("not_charged")) {
    if (/unpric/.test(reason)) return { group: "not_charged", reason: "unpriced" };
    if (/error|fail/.test(reason)) return { group: "not_charged", reason: "error" };
    if (/owner/.test(reason)) return { group: "not_charged", reason: "owner" };
    if (/releas|cancel/.test(reason)) return { group: "not_charged", reason: "released" };
    if (/free|promo/.test(reason)) return { group: "bonus", reason: "free" };
    return { group: "not_charged", reason: "other" };
  }
  if (/err|fail|ошиб|отмен|cancel/.test(status)) return { group: "not_charged", reason: "error" };
  if (reason === "charged") return { group: "spend", reason: "spend" };
  if (CALL_KINDS.has(kind)) {
    if (credits < 0) return { group: "spend", reason: "spend" };
    // ноль кредитов у вызова — это не списание (бесплатный/нерасценённый вызов)
    return { group: "not_charged", reason: credits === 0 ? "zero" : "other" };
  }
  if (credits < 0) return { group: "spend", reason: "spend" };
  if (credits === 0) return { group: "not_charged", reason: "zero" };
  return { group: "other", reason: "other" };
}

function usageStatusText(cls: UsageClass): { text: string; short: string; tone: RowTone } {
  if (cls.group === "spend") return { text: "списание (оценка)", short: "оценка", tone: "muted" };
  if (cls.group === "bonus") return { text: "бесплатно", short: "бесплатно", tone: "muted" };
  if (cls.group === "topup") return { text: "зачислено", short: "зачислено", tone: "ok" };
  if (cls.group === "returns") return { text: "возврат", short: "возврат", tone: "ok" };
  switch (cls.reason) {
    case "error":
      return { text: "не списано: ошибка", short: "ошибка", tone: "bad" };
    case "released":
      return { text: "не списано: резерв снят", short: "резерв снят", tone: "warn" };
    case "unpriced":
      return { text: "не списано: нет цены", short: "нет цены", tone: "warn" };
    case "owner":
      return { text: "не списано: касса выключена", short: "касса выкл.", tone: "muted" };
    case "free":
      return { text: "бесплатно", short: "бесплатно", tone: "muted" };
    case "zero":
      return { text: "не списано: 0 кр", short: "не списано", tone: "muted" };
    default:
      return { text: "не списано", short: "не списано", tone: "muted" };
  }
}

const USAGE_KIND_RU: Record<string, string> = {
  image: "Картинки",
  video: "Видео",
  audio: "Озвучка",
  music: "Музыка",
  llm: "Текст",
  transcript: "Транскрипт",
  settle: "Списание",
  topup: "Пополнение",
  promo: "Бонус",
  release: "Резерв снят",
  refund: "Возврат",
  adjust: "Корректировка",
};

export function usageKindLabel(kind: string | null | undefined): string {
  const k = norm(kind);
  if (!k) return "Вызов";
  return USAGE_KIND_RU[k] ?? LEDGER_KIND_RU[k] ?? k;
}

/** Строка оценки по вызовам → строка истории (для fallback и раздела «Оценка»). */
export function usageRowToRow(row: UsageRowLike, locale: "ru" | "en" = "ru"): HistoryRow {
  const cls = usageRowClass(row);
  const kind = norm(row.kind);
  const credits = usageCredits(row);
  const abs = absCreditsText(row.credits_delta, row.credits_delta_micro);
  // У «не списано» и бонусов суммы нет: показываем 0, а не фантомный минус.
  let sign: 1 | 0 | -1 = 0;
  if (cls.group !== "not_charged" && cls.group !== "bonus") {
    sign = credits > 0 ? 1 : credits < 0 ? -1 : 0;
  }
  const { day, time } = mskParts(row.created_at, locale);
  const status = usageStatusText(cls);
  const kindText = usageKindLabel(kind);
  const title = String(row.description || row.model || kindText).trim() || kindText;
  const subParts: string[] = [];
  if (CALL_KINDS.has(kind)) {
    subParts.push(kindText);
    if (row.model) subParts.push(String(row.model));
    if (row.provider) subParts.push(String(row.provider));
    if (row.units_label) subParts.push(String(row.units_label));
  } else {
    if (row.model) subParts.push(String(row.model));
    if (row.units_label) subParts.push(String(row.units_label));
  }
  if (cls.group === "not_charged" && row.cost_usd != null) {
    subParts.push(`себестоимость $${Number(row.cost_usd).toFixed(4)}`);
  }
  const subtitle = joinParts(subParts);
  return {
    key: `usage:${row.id}`,
    kind,
    group: cls.group,
    title,
    subtitle,
    day,
    time,
    amount: signedAmountText(sign, abs),
    sign,
    statusText: status.text,
    statusShort: status.short,
    tone: status.tone,
    reason: cls.reason,
    tooltip: [title, subtitle].filter(Boolean).join(" · "),
  };
}

/**
 * Фильтр fallback-чипсов по уже размеченным строкам. В fallback снятый резерв
 * лежит в группе «не списано», но по смыслу относится к «Возвратам и резервам».
 */
export function fallbackRowMatchesChip(
  row: Pick<HistoryRow, "group" | "reason">,
  chip: LedgerChip,
): boolean {
  if (chip === "all") return true;
  if (chip === "returns") return row.group === "returns" || row.reason === "released";
  return row.group === chip;
}

/** Фильтр для чипсов раздела «Оценка по вызовам». */
export function usageRowMatchesChip(
  row: UsageRowLike,
  chip: "all" | "spend" | "not_charged" | "bonus",
): boolean {
  if (chip === "all") return true;
  return usageRowClass(row).group === chip;
}

/* ─────────────────────────── fallback: balance.entries ─────────────────────────── */

export interface BalanceEntryLike {
  kind?: string | null;
  delta_micro?: number | null;
  delta_credits?: string | null;
  memo?: string | null;
  created_at?: string | null;
  cost_usd?: number | null;
}

/** Проводка из /api/billing/balance (fallback, если ledger ещё не готов). */
export function balanceEntryToRow(raw: BalanceEntryLike, index = 0, locale: "ru" | "en" = "ru"): HistoryRow {
  const entry: LedgerEntry = {
    id: `balance-${index}`,
    kind: String(raw.kind ?? ""),
    delta_micro: num(raw.delta_micro),
    delta_credits: absCreditsText(raw.delta_credits, raw.delta_micro),
    memo: raw.memo ?? null,
    project_id: null,
    project_title: null,
    step_code: null,
    ref_table: null,
    created_at: String(raw.created_at ?? ""),
    balance_after_micro: null,
    status: null,
  };
  return ledgerEntryToRow(entry, locale);
}

/* ─────────────────────────── разбор ответа и клиент ─────────────────────────── */

function zeroSummary(): LedgerSummary {
  return {
    spent_micro: 0,
    spent_credits: "0",
    topup_micro: 0,
    topup_credits: "0",
    promo_micro: 0,
    promo_credits: "0",
    released_micro: 0,
    released_credits: "0",
    balance_micro: 0,
    balance_credits: "0",
    held_micro: 0,
    held_credits: "0",
  };
}

const firstDefined = (obj: Record<string, unknown>, keys: string[]): unknown => {
  for (const k of keys) {
    if (obj[k] !== undefined && obj[k] !== null) return obj[k];
  }
  return undefined;
};

const microToCreditsStr = (micro: number): string => {
  const v = micro / 1_000_000;
  return Math.abs(v - Math.round(v)) < 1e-9 ? String(Math.round(v)) : v.toFixed(2).replace(/0+$/, "").replace(/\.$/, "");
};

/** Нормализация summary: терпима к отсутствию части полей, но контракт — полный. */
export function normalizeLedgerSummary(raw: unknown): LedgerSummary {
  const base = zeroSummary();
  if (!raw || typeof raw !== "object") return base;
  const r = raw as Record<string, unknown>;
  const spentMicro = num(firstDefined(r, ["spent_micro", "charged_micro", "total_spent_micro"]));
  const topupMicro = num(firstDefined(r, ["topup_micro"]));
  const promoMicro = num(firstDefined(r, ["promo_micro"]));
  const releasedMicro = num(firstDefined(r, ["released_micro"]));
  const balanceMicro = num(firstDefined(r, ["balance_micro"]));
  const heldMicro = num(firstDefined(r, ["held_micro"]));
  const pickCredits = (keys: string[], micro: number): string => {
    const v = firstDefined(r, keys);
    return v == null ? microToCreditsStr(micro) : String(v);
  };
  return {
    spent_micro: spentMicro,
    spent_credits: pickCredits(["spent_credits", "charged_credits", "total_spent_credits"], spentMicro),
    topup_micro: topupMicro,
    topup_credits: pickCredits(["topup_credits"], topupMicro),
    promo_micro: promoMicro,
    promo_credits: pickCredits(["promo_credits"], promoMicro),
    released_micro: releasedMicro,
    released_credits: pickCredits(["released_credits"], releasedMicro),
    balance_micro: balanceMicro,
    balance_credits: pickCredits(["balance_credits"], balanceMicro),
    held_micro: heldMicro,
    held_credits: pickCredits(["held_credits"], heldMicro),
  };
}

/** Нормализация проводки; null — если запись не похожа на проводку. */
export function normalizeLedgerEntry(raw: unknown, index = 0): LedgerEntry | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const kind = String(r.kind ?? "").trim();
  if (!kind) return null;
  const deltaMicro = num(firstDefined(r, ["delta_micro"]));
  const id = firstDefined(r, ["id"]);
  return {
    id: id == null ? `row-${index}` : (id as string | number),
    kind,
    delta_micro: deltaMicro,
    delta_credits: absCreditsText(r.delta_credits == null ? null : String(r.delta_credits), deltaMicro),
    memo: r.memo == null ? null : String(r.memo),
    project_id: r.project_id == null || r.project_id === "" ? null : Number(r.project_id),
    project_title: r.project_title == null ? null : String(r.project_title),
    step_code: r.step_code == null ? null : String(r.step_code),
    ref_table: r.ref_table == null ? null : String(r.ref_table),
    created_at: String(r.created_at ?? ""),
    balance_after_micro:
      r.balance_after_micro == null || !Number.isFinite(Number(r.balance_after_micro))
        ? null
        : Number(r.balance_after_micro),
    status: r.status == null ? null : String(r.status),
    ref_ids: Array.isArray(r.ref_ids) ? (r.ref_ids as unknown[]) : undefined,
  };
}

/** Разбор ответа /api/billing/ledger. null — если это не ledger-ответ. */
export function parseLedgerResponse(raw: unknown): LedgerResponse | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (!Array.isArray(r.entries)) return null;
  const entries = r.entries.map((e, i) => normalizeLedgerEntry(e, i)).filter((e): e is LedgerEntry => e !== null);
  return {
    enabled: r.enabled === true,
    unlimited: r.unlimited === true,
    entries,
    total: Math.max(0, Math.round(num(r.total, entries.length))),
    limit: Math.max(0, Math.round(num(r.limit, entries.length))),
    offset: Math.max(0, Math.round(num(r.offset, 0))),
    summary: normalizeLedgerSummary(r.summary),
  };
}

/** Режим кассы: `ledger` — реальные списания пишутся; `owner` — касса не ведётся. */
export function ledgerMode(resp: Pick<LedgerResponse, "enabled" | "unlimited"> | null | undefined): "ledger" | "owner" | "unknown" {
  if (!resp) return "unknown";
  return resp.enabled && !resp.unlimited ? "ledger" : "owner";
}

export interface LedgerQuery {
  limit?: number;
  offset?: number;
  kind?: string | string[] | null;
  project_id?: number | string | null;
  from?: string | null;
  to?: string | null;
}

/** URL запроса истории. Пустые параметры не отправляются; kind-массив идёт CSV. */
export function buildLedgerUrl(query: LedgerQuery = {}): string {
  const p = new URLSearchParams();
  if (query.limit != null) p.set("limit", String(query.limit));
  if (query.offset != null && query.offset > 0) p.set("offset", String(query.offset));
  const kinds = Array.isArray(query.kind)
    ? query.kind.map((k) => String(k).trim()).filter(Boolean).join(",")
    : String(query.kind ?? "").trim();
  if (kinds) p.set("kind", kinds);
  if (query.project_id != null && String(query.project_id).trim() !== "") p.set("project_id", String(query.project_id));
  if (query.from) p.set("from", String(query.from));
  if (query.to) p.set("to", String(query.to));
  const qs = p.toString();
  return `/api/billing/ledger${qs ? `?${qs}` : ""}`;
}

export class LedgerHttpError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "LedgerHttpError";
    this.status = status;
  }
}

/**
 * Запрос страницы леджера. Ошибки пробрасываются — вызывающий код обязан
 * показать fallback/ошибку, а не падать. Авторизация — как у остальных
 * запросов панели: same-origin (cookie сессии), без ручного Authorization.
 */
export async function fetchLedger(query: LedgerQuery = {}, signal?: AbortSignal): Promise<LedgerResponse> {
  const res = await fetch(buildLedgerUrl(query), { credentials: "same-origin", cache: "no-store", signal });
  if (!res.ok) {
    let detail = "";
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body?.detail === "string") detail = body.detail;
    } catch {
      /* тело не JSON — не важно */
    }
    throw new LedgerHttpError(res.status, detail || `HTTP ${res.status}`);
  }
  const raw = (await res.json()) as unknown;
  const parsed = parseLedgerResponse(raw);
  if (!parsed) throw new LedgerHttpError(res.status, "Леджер вернул неожиданный формат");
  return parsed;
}

/* ─────────────────────────── админская история операций ─────────────────────────── */

/** Проводка в ответе /api/admin/users/{id}/ledger (старые и новые поля). */
export interface AdminLedgerLike {
  id?: string | number;
  ts?: string | null;
  /** Запасной вариант даты, если админ-ручка когда-нибудь начнёт отдавать ledger-поле. */
  created_at?: string | null;
  kind?: string | null;
  amount?: number | null;
  delta_micro?: number | null;
  delta_credits?: string | null;
  reason?: string | null;
  memo?: string | null;
  admin?: string | null;
  source?: string | null;
  project_id?: number | null;
  project_title?: string | null;
  step_code?: string | null;
  ref_table?: string | null;
  balance_after?: number | null;
  balance_after_micro?: number | null;
  status?: string | null;
}

export interface AdminAmountView {
  text: string;
  sign: 1 | 0 | -1;
}

/** Сумма админской проводки: сначала delta_micro/delta_credits, потом старый amount. */
export function adminLedgerAmount(e: AdminLedgerLike): AdminAmountView {
  if (e.delta_micro != null && Number.isFinite(Number(e.delta_micro))) {
    const micro = Number(e.delta_micro);
    const legacyAmount = e.amount != null && Number.isFinite(Number(e.amount)) ? Number(e.amount) : null;
    // Нулевой delta_micro при ненулевом старом amount — это старый формат
    // (новый бэкенд шлёт delta_micro и delta_credits вместе); не теряем сумму.
    const isLegacyZero = micro === 0 && e.delta_credits == null && legacyAmount != null && legacyAmount !== 0;
    if (!isLegacyZero) {
      const sign: 1 | 0 | -1 = micro > 0 ? 1 : micro < 0 ? -1 : 0;
      return { text: signedAmountText(sign, absCreditsText(e.delta_credits ?? null, micro)), sign };
    }
  }
  if (e.delta_credits != null) {
    const raw = String(e.delta_credits).trim();
    const neg = /^-|^−/.test(raw);
    const pos = raw.startsWith("+");
    const sign: 1 | 0 | -1 = neg ? -1 : pos ? 1 : 0;
    return { text: signedAmountText(sign, absCreditsText(raw)), sign };
  }
  const amount = e.amount != null && Number.isFinite(Number(e.amount)) ? Number(e.amount) : 0;
  const sign: 1 | 0 | -1 = amount > 0 ? 1 : amount < 0 ? -1 : 0;
  return { text: signedAmountText(sign, creditsFromMicro(Math.abs(amount) * 1_000_000)), sign };
}

/**
 * «Баланс после» для админской истории. Приоритет — balance_after_micro
 * (точный, с учётом холдов/входящего остатка). Если его нет — старое поле
 * balance_after. null — «—»: выдумывать остаток нельзя.
 */
export function adminLedgerBalanceAfter(e: AdminLedgerLike): { text: string; known: boolean } {
  if (e.balance_after_micro != null && Number.isFinite(Number(e.balance_after_micro))) {
    return { text: creditsFromMicro(Number(e.balance_after_micro)), known: true };
  }
  if (e.balance_after != null && Number.isFinite(Number(e.balance_after))) {
    const v = Number(e.balance_after);
    const rounded = Math.abs(v - Math.round(v)) < 1e-9 ? String(Math.round(v)) : v.toFixed(2).replace(/0+$/, "").replace(/\.$/, "");
    return { text: rounded.replace(".", ","), known: true };
  }
  return { text: "—", known: false };
}

const ADMIN_TOPUP_SOURCE: { re: RegExp; label: string }[] = [
  { re: /крипт|bitcoin|btc|usdt|tron|ethereum|eth\b|crypto/i, label: "Крипто-пополнение" },
  { re: /купон|coupon/i, label: "Купон" },
  { re: /стартов/i, label: "Стартовый баланс" },
  { re: /подписк|subscription|plan/i, label: "Подписка" },
];

/**
 * Источник админской проводки. Раньше все topup подписывались
 * «администратор», включая крипту; теперь крипта/купон/старт/подписка
 * различаются по ref_table и memo, а «администратор» остаётся только ручным
 * начислениям.
 */
export function adminLedgerSource(e: AdminLedgerLike): string {
  const explicit = String(e.source ?? "").trim();
  if (explicit) return explicit;
  const src = ledgerSourceLabel(e.ref_table);
  if (src) return src;
  const memo = String(e.memo ?? e.reason ?? "").trim();
  if (memo) {
    for (const { re, label } of ADMIN_TOPUP_SOURCE) {
      if (re.test(memo)) return label;
    }
  }
  const kind = norm(e.kind);
  if (kind === "settle") return "Списание по факту";
  const admin = String(e.admin ?? "").trim();
  if (admin && admin.toLowerCase() !== "администратор") return admin;
  if (kind === "topup") {
    // старый бэкенд всем topup ставил «администратор»: без явных признаков
    // ручного начисления подписывать так нельзя
    return "Система / пополнение";
  }
  return admin || "Система";
}

/** Проект/шаг админской проводки: «Проект · шаг». */
export function adminLedgerProject(e: AdminLedgerLike): string {
  const parts: string[] = [];
  const title = String(e.project_title ?? "").trim();
  const id = e.project_id;
  if (title) parts.push(title);
  else if (id != null && String(id).trim() !== "") parts.push(`Проект ${id}`);
  const step = String(e.step_code ?? "").trim();
  if (step) parts.push(`шаг ${step}`);
  return parts.join(" · ");
}
