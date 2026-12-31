"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { PLANS, PLAN_GROUPS, fmtRub, limitRows } from "@/lib/pricing";
import { FactoryMini, FactoryStyles } from "@/components/home/factory-cards";
import { PanelShell, Section, Empty, card, ACCENT } from "./ui";
import { CryptoTopupModal } from "@/components/billing/crypto-topup-modal";
import { useLang, useT } from "@/i18n/provider";
import type { TFunction } from "@/i18n";
import {
  FALLBACK_CHIPS,
  LEDGER_CHIPS,
  USAGE_CHIPS,
  balanceEntryToRow,
  chipServerKind,
  creditsFromMicro,
  fallbackRowMatchesChip,
  fetchLedger,
  ledgerEntryToRow,
  usageRowClass,
  usageRowToRow,
  type HistoryRow,
  type LedgerChip,
  type LedgerEntry,
  type LedgerSummary,
  type RowTone,
  type UsageRowLike,
} from "@/lib/ledger";

/** Ответ /api/billing/balance — остаток и последние проводки (fallback-источник). */
type Balance = {
  unlimited: boolean;
  balance_credits: string;
  balance_micro: number;
  held_micro: number;
  free_tier: {
    active: boolean;
    granted_usd: number;
    cap_usd: number;
    projects: number;
    max_projects: number;
    reason: string;
  };
  entries: {
    kind: string;
    delta_micro: number;
    delta_credits: string;
    cost_usd: number | null;
    memo: string | null;
    created_at: string | null;
  }[];
};

type KindItem = { calls: number; credits: string; credits_micro: number; cost_usd: number | null };

/** Ответ /api/billing/usage-history — оценка расходов по моделям и последние вызовы. */
type Usage = {
  summary: {
    total_spent_credits: string;
    total_spent_micro: number;
    total_cost_usd: number | null;
    by_kind: Record<string, KindItem>;
  };
  models: {
    model: string;
    display_name: string;
    kind: string;
    provider: string;
    calls: number;
    units: number;
    unit_label: string;
    credits_spent: string;
    cost_usd: number | null;
  }[];
  recent: UsageRowLike[];
  is_admin: boolean;
};

type ProjectCost = {
  project_id: number;
  title: string;
  calls: number;
  cost_usd: number;
};

const KIND_LABEL: Record<string, string> = {
  image: "Картинки",
  video: "Видео",
  audio: "Озвучка",
  music: "Музыка",
  transcript: "Транскрипт",
  llm: "Текст",
  topup: "Пополнение",
  settle: "Списание",
  promo: "Бонус",
  coupon: "Купон",
};

const CURRENT_PLAN = "start";
/** Сколько проводок леджера грузим за раз (бэкенд принимает 1..200). */
const LEDGER_PAGE = 50;
/** Сколько строк оценки по вызовам показываем сразу. */
const ESTIMATE_PAGE = 20;

const usd = (v: number | null | undefined) =>
  v == null ? "—" : `$${v.toFixed(v < 0.1 ? 4 : 2)}`;

const errText = (e: unknown, t: TFunction) => {
  if (e instanceof Error && e.message) {
    const translated = t(e.message);
    return translated === e.message ? e.message : translated;
  }
  return t("Запрос не удался");
};

/** Поле-строка леджера: переводим, только если это известная подпись; пользовательский текст не трогаем. */
function trField(s: string, t: TFunction): string {
  if (!s) return s;
  // Текстовый вызов: заголовок «Текстовый запрос (N токенов)» и единица «N токенов».
  let m = /^Текстовый запрос \((.+?) токенов\)$/.exec(s);
  if (m) return t("Текстовый запрос ({n} токенов)", { n: m[1] });
  m = /^(.+?) токенов$/.exec(s);
  if (m) return t("{n} токенов", { n: m[1] });
  const x = t(s);
  return x === s ? s : x;
}

/** Один фрагмент memo с сервера: известные шаблоны переводим, пользовательский текст не трогаем. */
function trLedgerSegment(part: string, t: TFunction): string {
  if (!part) return part;
  // Пополнение криптой: 10.00$ (USDT/tron), счёт fb2afec0 [— переплата, начислено по факту]
  let m = /^Пополнение криптой: (.+), счёт (\S+)( — переплата, начислено по факту)?$/.exec(part);
  if (m) {
    const base = t("Пополнение криптой: {amount}, счёт {id}", { amount: m[1], id: m[2] });
    return m[3] ? base + " " + t("— переплата, начислено по факту") : base;
  }
  m = /^шаг (.+?) не завершён \((.+)\)$/.exec(part);
  if (m) return t("шаг {step} не завершён ({error})", { step: m[1], error: m[2] });
  if (part === "Отмена генерации пользователем") return t("Отмена генерации пользователем");
  m = /^Сбой генерации \((.+)\)$/.exec(part);
  if (m) return t("Сбой генерации ({error})", { error: m[1] });
  m = /^Сбой\/отмена (.+) генерации (.+)$/.exec(part);
  if (m) return t("Сбой/отмена {provider} генерации {media}", { provider: m[1], media: m[2] });
  m = /^Сбой\/отмена генерации (.+)$/.exec(part);
  if (m) return t("Сбой/отмена генерации {media}", { media: m[1] });
  m = /^Генерация (.+) \((.+)\)$/.exec(part);
  if (m) return t("Генерация {media} ({model})", { media: m[1], model: m[2] });
  m = /^(.+) генерация (.+) \((.+)\)$/.exec(part);
  if (m) return t("{provider} генерация {media} ({label})", { provider: m[1], media: m[2], label: m[3] });
  m = /^Активация купона (.+)$/.exec(part);
  if (m) return t("Активация купона {code}", { code: m[1] });
  m = /^Подписка (.+)$/.exec(part);
  if (m) return t("Подписка {plan}", { plan: m[1] });
  m = /^бесплатный уровень: (.+)$/.exec(part);
  if (m) return t("бесплатный уровень: {step}", { step: m[1] });
  m = /^unpriced (\d+) из (\d+), оценка каталога (\$[\d.]+) не списана$/.exec(part);
  if (m) return t("unpriced {n} из {total}, оценка каталога {usd} не списана", { n: m[1], total: m[2], usd: m[3] });
  m = /^факт не записан, оценка (\$[\d.]+) не списана$/.exec(part);
  if (m) return t("факт не записан, оценка {usd} не списана", { usd: m[1] });
  if (part === "Ошибка валидации модели") return t("Ошибка валидации модели");
  if (part === "истёк срок резерва") return t("истёк срок резерва");
  if (part === "стартовый баланс при заведении учётки") return t("стартовый баланс при заведении учётки");
  return trField(part, t);
}

/** Составная строка леджера («шаг 2 · остаток после 10 кр · Пополнение»): переводим части по отдельности. */
function trLedgerText(s: string, t: TFunction): string {
  if (!s) return s;
  return s
    .split(" · ")
    .map((part) => {
      const step = /^шаг (.+)$/.exec(part);
      if (step) return t("шаг {n}", { n: step[1] });
      const bal = /^остаток после (.+) кр$/.exec(part);
      if (bal) return t("остаток после {n} кр", { n: bal[1] });
      const cost = /^себестоимость (\$.*)$/.exec(part);
      if (cost) return t("себестоимость {cost}", { cost: cost[1] });
      if (part.includes("; ")) {
        return part
          .split("; ")
          .map((seg) => trLedgerSegment(seg, t))
          .join("; ");
      }
      return trLedgerSegment(part, t);
    })
    .join(" · ");
}

const EMPTY_BY_CHIP: Record<LedgerChip, string> = {
  all: "Проводок пока нет",
  spend: "Списаний пока нет",
  topup: "Пополнений пока нет",
  bonus: "Бонусов пока нет",
  returns: "Возвратов и снятых резервов пока нет",
  not_charged: "Несписанных вызовов пока нет",
};

/** Данные о деньгах: то, что реально посчитал сервер, без выдуманных чисел. */
function useMoneyData(nonce: number) {
  const t = useT("billing");
  const [balance, setBalance] = useState<Balance | null>(null);
  const [usage, setUsage] = useState<Usage | null>(null);
  const [projects, setProjects] = useState<ProjectCost[]>([]);
  const [projectsVisible, setProjectsVisible] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    const get = async <T,>(url: string): Promise<T | null> => {
      try {
        const r = await fetch(url, { credentials: "same-origin" });
        if (!r.ok) return null;
        return (await r.json()) as T;
      } catch {
        return null;
      }
    };
    (async () => {
      setLoading(true);
      const [b, u, p] = await Promise.all([
        get<Balance>("/api/billing/balance?limit=20"),
        get<Usage>("/api/billing/usage-history?limit=100"),
        get<{ projects: ProjectCost[] }>("/api/llm-costs/projects"),
      ]);
      if (!alive) return;
      setBalance(b);
      setUsage(u);
      // Разрез по проектам закрыт для участников: ручка владельца отвечает 404,
      // и это не ошибка — просто раздел не показываем.
      setProjects(p?.projects ?? []);
      setProjectsVisible(p !== null);
      setError(!b && !u ? t("Биллинг не ответил — показывать нечего") : null);
      setLoading(false);
    })();
    return () => {
      alive = false;
    };
  }, [nonce, t]);

  return { balance, usage, projects, projectsVisible, error, loading };
}

type OverviewState = {
  status: "loading" | "ready" | "error";
  enabled: boolean;
  unlimited: boolean;
  summary: LedgerSummary | null;
  error: string | null;
};

/** Сводка по ВСЕМ проводкам (без kind-фильтра): «Израсходовано», баланс, режим кассы. */
function useLedgerOverview(nonce: number): OverviewState {
  const t = useT("billing");
  const [state, setState] = useState<OverviewState>({
    status: "loading",
    enabled: true,
    unlimited: false,
    summary: null,
    error: null,
  });
  useEffect(() => {
    const ac = new AbortController();
    let alive = true;
    setState((s) => ({ ...s, status: "loading", error: null }));
    fetchLedger({ limit: 1, offset: 0 }, ac.signal)
      .then((resp) => {
        if (!alive) return;
        setState({
          status: "ready",
          enabled: resp.enabled,
          unlimited: resp.unlimited,
          summary: resp.summary,
          error: null,
        });
      })
      .catch((e) => {
        if (!alive || ac.signal.aborted) return;
        setState({ status: "error", enabled: true, unlimited: false, summary: null, error: errText(e, t) });
      });
    return () => {
      alive = false;
      ac.abort();
    };
  }, [nonce, t]);
  return state;
}

type PageState = {
  status: "loading" | "ready" | "error";
  enabled: boolean;
  unlimited: boolean;
  entries: LedgerEntry[];
  total: number;
  summary: LedgerSummary | null;
  error: string | null;
  loadingMore: boolean;
  moreError: string | null;
};

const initialPage = (): PageState => ({
  status: "loading",
  enabled: true,
  unlimited: false,
  entries: [],
  total: 0,
  summary: null,
  error: null,
  loadingMore: false,
  moreError: null,
});

/** Страница истории леджера под выбранный чипс + догрузка «Показать ещё». */
function useLedgerPage(chip: LedgerChip, nonce: number): { page: PageState; loadMore: () => void } {
  const t = useT("billing");
  const kind = chipServerKind(chip);
  const [page, setPage] = useState<PageState>(initialPage);
  const pageRef = useRef(page);
  const tokenRef = useRef(0);
  useEffect(() => {
    pageRef.current = page;
  }, [page]);

  useEffect(() => {
    const token = ++tokenRef.current;
    const ac = new AbortController();
    setPage(initialPage());
    fetchLedger({ limit: LEDGER_PAGE, offset: 0, kind }, ac.signal)
      .then((resp) => {
        if (token !== tokenRef.current) return;
        setPage({
          status: "ready",
          enabled: resp.enabled,
          unlimited: resp.unlimited,
          entries: resp.entries,
          total: resp.total,
          summary: resp.summary,
          error: null,
          loadingMore: false,
          moreError: null,
        });
      })
      .catch((e) => {
        if (token !== tokenRef.current) return;
        setPage({
          status: "error",
          enabled: true,
          unlimited: false,
          entries: [],
          total: 0,
          summary: null,
          error: errText(e, t),
          loadingMore: false,
          moreError: null,
        });
      });
    return () => {
      ac.abort();
      if (tokenRef.current === token) tokenRef.current += 1;
    };
  }, [chip, nonce, kind, t]);

  const loadMore = useCallback(() => {
    const cur = pageRef.current;
    if (cur.status !== "ready" || cur.loadingMore || cur.entries.length >= cur.total) return;
    const token = tokenRef.current;
    const offset = cur.entries.length;
    setPage((s) => ({ ...s, loadingMore: true, moreError: null }));
    fetchLedger({ limit: LEDGER_PAGE, offset, kind: chipServerKind(chip) })
      .then((resp) => {
        if (token !== tokenRef.current) return;
        setPage((s) => {
          if (s.status !== "ready") return s;
          const seen = new Set(s.entries.map((e) => String(e.id)));
          const next = [...s.entries, ...resp.entries.filter((e) => !seen.has(String(e.id)))];
          return {
            ...s,
            entries: next,
            total: resp.total,
            summary: resp.summary,
            enabled: resp.enabled,
            unlimited: resp.unlimited,
            loadingMore: false,
            moreError: null,
          };
        });
      })
      .catch((e) => {
        if (token !== tokenRef.current) return;
        setPage((s) => ({ ...s, loadingMore: false, moreError: errText(e, t) }));
      });
  }, [chip, t]);

  return { page, loadMore };
}

const TONE_COLOR: Record<RowTone, string> = {
  ok: ACCENT,
  warn: "#fbbf24",
  bad: "#f87171",
  muted: "#a1a1aa",
};

function HistoryPill({ text, tone }: { text: string; tone: RowTone }) {
  const c = TONE_COLOR[tone] ?? "#a1a1aa";
  return (
    <span className="shrink-0 rounded-md px-1.5 py-0.5 text-[11px] leading-none" style={{ color: c, background: c + "1f" }}>
      {text}
    </span>
  );
}

function HistoryRowView({ row }: { row: HistoryRow }) {
  const t = useT("billing");
  const title = trField(row.title, t);
  const subtitle = trLedgerText(row.subtitle, t);
  return (
    <div
      title={row.tooltip ? [title, subtitle].filter(Boolean).join(" · ") : undefined}
      className="flex items-start gap-2 rounded-[10px] px-2 py-2 transition-colors hover:bg-white/[0.04]"
    >
      <span className="w-10 shrink-0 pt-0.5 text-right leading-tight">
        <span className="block text-[12px] text-zinc-500">{row.day}</span>
        {row.time ? <span className="block text-[10px] text-zinc-600">{row.time}</span> : null}
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm text-zinc-200">{title}</span>
        {subtitle ? <span className="block truncate text-[11px] text-zinc-500">{subtitle}</span> : null}
      </span>
      <span className="flex shrink-0 flex-col items-end gap-1">
        <span
          className="text-sm tabular-nums"
          style={{ color: row.sign > 0 ? ACCENT : row.sign < 0 ? "#e4e4e7" : "#71717a" }}
        >
          {row.amount}
        </span>
        <HistoryPill text={trField(row.statusShort, t)} tone={row.tone} />
      </span>
    </div>
  );
}

export function PaymentsPanel({ onClose }: { onClose: () => void }) {
  const t = useT("billing");
  const lang = useLang();
  const [nonce, setNonce] = useState(0);
  const reload = () => setNonce((n) => n + 1);

  const { balance, usage, projects, projectsVisible, error, loading } = useMoneyData(nonce);
  const overview = useLedgerOverview(nonce);
  const [chip, setChip] = useState<LedgerChip>("all");
  const { page, loadMore } = useLedgerPage(chip, nonce);
  const [estChip, setEstChip] = useState<"all" | "spend" | "not_charged" | "bonus">("all");
  const [estLimit, setEstLimit] = useState(ESTIMATE_PAGE);
  const [cryptoOpen, setCryptoOpen] = useState(false);

  useEffect(() => {
    setEstLimit(ESTIMATE_PAGE);
  }, [estChip, nonce]);

  // В леджер-режиме чипса «Не списано» нет (это только fallback-группа).
  useEffect(() => {
    if (chip === "not_charged" && page.status === "ready") setChip("all");
  }, [chip, page.status]);

  const summary = overview.status === "ready" ? overview.summary : null;
  // Касса не ведётся в owner-режиме и при admin-режиме (accounts_enabled=false).
  const ownerMode = balance?.unlimited === true || overview.enabled === false || overview.unlimited === true;

  const usageRecent = useMemo(() => usage?.recent ?? [], [usage]);
  const estimateSpent = usage?.summary.total_spent_credits ?? "0";
  const costUsd = usage?.summary.total_cost_usd ?? null;
  // Себестоимость видит только владелец: участнику биллинг отдаёт null.
  const showUsd = usage?.is_admin === true;
  const free = balance?.free_tier;

  // Леджер недоступен (404/сеть/ошибка) — честный fallback, панель не падает.
  const ledgerDown = overview.status === "error" || page.status === "error";
  const historyLoading = !ledgerDown && page.status === "loading";
  const chips = ledgerDown ? FALLBACK_CHIPS : LEDGER_CHIPS;
  const ledgerErrorText = page.error ?? overview.error;
  const fallbackLabel = usageRecent.length > 0 ? t("оценка по вызовам") : t("последние проводки баланса");

  const fallbackRows = useMemo<HistoryRow[]>(() => {
    if (usageRecent.length > 0) return usageRecent.map((r) => usageRowToRow(r, lang));
    return (balance?.entries ?? []).map((e, i) => balanceEntryToRow(e, i, lang));
  }, [usageRecent, balance, lang]);

  const fallbackVisible = useMemo(
    () => fallbackRows.filter((r) => fallbackRowMatchesChip(r, chip)),
    [fallbackRows, chip],
  );

  const historyRows: HistoryRow[] = useMemo(() => {
    if (ledgerDown) return fallbackVisible;
    return page.entries.map((e) => ledgerEntryToRow(e, lang));
  }, [ledgerDown, fallbackVisible, page.entries, lang]);

  const shownCount = historyRows.length;
  const totalCount = ledgerDown ? fallbackVisible.length : page.total;

  const estimateRows = useMemo<HistoryRow[]>(() => {
    // Пополнения — не вызовы: они живут в леджере, а не в оценке.
    return usageRecent
      .filter((r) => usageRowClass(r).group !== "topup")
      .filter((r) => estChip === "all" || usageRowClass(r).group === estChip)
      .map((r) => usageRowToRow(r, lang));
  }, [usageRecent, estChip, lang]);

  const estimateVisible = estimateRows.slice(0, estLimit);

  const models = useMemo(
    () =>
      [...(usage?.models ?? [])]
        .sort((a, b) => (b.cost_usd ?? 0) - (a.cost_usd ?? 0) || b.calls - a.calls)
        .slice(0, 8),
    [usage],
  );

  const projectRows = useMemo(
    () => [...projects].sort((a, b) => (b.cost_usd ?? 0) - (a.cost_usd ?? 0)).slice(0, 8),
    [projects],
  );

  const balanceCredits = balance?.balance_credits ?? summary?.balance_credits ?? null;
  const heldMicro = balance?.held_micro ?? summary?.held_micro ?? null;
  const progressPct: number | null =
    !ownerMode && summary
      ? (() => {
          const spentMicro = Math.max(0, summary.spent_micro);
          const totalMicro = spentMicro + Math.max(0, summary.balance_micro) + Math.max(0, summary.held_micro);
          return totalMicro > 0 ? Math.min(100, Math.max(0, (spentMicro / totalMicro) * 100)) : 0;
        })()
      : null;

  const spentLine = ownerMode ? (
    <span>{t("Израсходовано: касса не ведётся — списания не проводятся")}</span>
  ) : overview.status === "ready" && summary ? (
    <span title={t("Нетто по леджеру: списания минус возвраты и корректировки; снятые резервы не входят")}>
      {t("Израсходовано по леджеру: {n} кр.", { n: summary.spent_credits })}
      {Number(summary.topup_micro) > 0 ? ` ${t("· пополнено {n} кр.", { n: summary.topup_credits })}` : ""}
      {showUsd && costUsd != null ? ` ${t("· себестоимость вызовов {usd}", { usd: usd(costUsd) })}` : ""}
    </span>
  ) : overview.status === "loading" ? (
    <span>{t("Израсходовано: считаю…")}</span>
  ) : (
    <span>{t("Леджер недоступен — оценка по вызовам: {n} кр. (не леджер)", { n: estimateSpent })}</span>
  );

  return (
    <>
      <PanelShell title={t("Оплата")} onClose={onClose}>
        <div className={card + " p-4"}>
          <div className="text-sm text-zinc-500">{t("Баланс")}</div>
          {ownerMode ? (
            <>
              <div className="mt-1 text-[28px] font-medium text-white">∞</div>
              <div className="mt-1.5 text-sm text-zinc-500">
                {t("Касса не ведётся (owner) — показана оценка по вызовам / фактические проводки")}
              </div>
            </>
          ) : balanceCredits != null ? (
            <>
              <div className="mt-1 text-[28px] font-medium text-white">
                {balanceCredits} <span className="text-[15px] text-zinc-500">{t("кредитов")}</span>
              </div>
              {heldMicro != null && heldMicro > 0 ? (
                <div className="mt-1.5 text-sm text-zinc-500">
                  {t("Заморожено под задачи: {n} кр.", { n: creditsFromMicro(heldMicro) })}
                </div>
              ) : null}
            </>
          ) : loading || overview.status === "loading" ? (
            <div className="mt-1 text-[15px] text-zinc-500">{t("считаю…")}</div>
          ) : (
            <div className="mt-1 text-[15px] text-zinc-500">{error ?? t("Баланс недоступен")}</div>
          )}

          {progressPct != null ? (
            <div
              className="mt-3 h-1.5 overflow-hidden rounded-full bg-white/[0.06]"
              title={t("Израсходовано {pct}% от доступного, замороженного и потраченного (по леджеру)", { pct: progressPct.toFixed(0) })}
            >
              <div className="h-full rounded-full" style={{ width: `${progressPct}%`, background: ACCENT }} />
            </div>
          ) : null}

          <div className="mt-1.5 text-sm text-zinc-500">{spentLine}</div>

          {free?.active ? (
            <div className="mt-2 rounded-[10px] border border-teal-400/20 bg-teal-400/[0.06] px-3 py-2 text-sm text-teal-200/80">
              {t("Подарочный режим: потрачено {spent} из {cap}, проектов {projects} из {max}", {
                spent: usd(free.granted_usd),
                cap: usd(free.cap_usd),
                projects: free.projects,
                max: free.max_projects,
              })}
              {free.reason ? ` · ${free.reason}` : ""}
            </div>
          ) : null}

          <div className="mt-3 flex items-center gap-2">
            <button
              type="button"
              onClick={() => setCryptoOpen(true)}
              className="h-9 rounded-[10px] px-3 text-[14px] font-medium transition-colors hover:brightness-110"
              style={{ background: "rgba(45,212,191,0.16)", color: ACCENT }}
            >
              {t("Пополнить криптой")}
            </button>
          </div>
          <div className="mt-1.5 text-[12px] text-zinc-600">
            {t("BTC, USDT (TRON / Ethereum). Кредиты придут после подтверждения сети и появятся в истории проводок.")}
          </div>
        </div>

        <Section
          title={t("История")}
          right={
            <span className="text-[11px] text-zinc-500">
              {ledgerDown ? t("резерв: {label}", { label: fallbackLabel }) : historyLoading ? t("загружаю…") : t("по леджеру")}
            </span>
          }
        >
          <div className="mb-2 flex flex-wrap gap-1">
            {chips.map((c) => {
              const active = c.id === chip;
              return (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => setChip(c.id)}
                  className="rounded-lg px-2 py-1 text-[13px] transition-colors"
                  style={
                    active
                      ? { background: "rgba(45,212,191,0.16)", color: ACCENT }
                      : { background: "rgba(255,255,255,0.04)", color: "#a1a1aa" }
                  }
                >
                  {t(c.label)}
                </button>
              );
            })}
          </div>

          {ledgerDown ? (
            <div className="mb-2 rounded-[10px] border border-amber-400/20 bg-amber-400/[0.06] px-3 py-2 text-[12px] leading-relaxed text-amber-200/80">
              <div className="flex items-start justify-between gap-2">
                <span>
                  {t("Леджер недоступен — история показана по резервному источнику ({label}). Это не фактические списания: полная история проводок появится, когда ручка заработает.", { label: fallbackLabel })}
                </span>
                <button
                  type="button"
                  onClick={reload}
                  className="shrink-0 rounded-md px-2 py-0.5 text-[12px] text-amber-200 transition-colors hover:bg-white/[0.06]"
                >
                  {t("Повторить")}
                </button>
              </div>
              {ledgerErrorText ? <div className="mt-1 text-[11px] text-amber-200/60">{t("Причина: {err}", { err: ledgerErrorText })}</div> : null}
              {usageRecent.length >= 100 ? (
                <div className="mt-1 text-[11px] text-amber-200/60">{t("Резервный источник отдаёт только последние 100 вызовов.")}</div>
              ) : null}
            </div>
          ) : null}

          {historyLoading ? (
            <Empty text={t("Загружаю историю…")} />
          ) : historyRows.length === 0 ? (
            <Empty
              text={
                ledgerDown
                  ? t(EMPTY_BY_CHIP[chip])
                  : chip === "all" && ownerMode
                    ? t("Касса не ведётся — фактических проводок нет")
                    : t(EMPTY_BY_CHIP[chip])
              }
            />
          ) : (
            <>
              <div className="mb-2 flex items-center justify-between text-[12px] text-zinc-500">
                <span>
                  {t("Показано {shown} из {total}", { shown: shownCount, total: totalCount })}
                </span>
                {chip !== "all" ? <span>{t(chips.find((c) => c.id === chip)?.label ?? "")}</span> : null}
              </div>
              <div className="space-y-1">
                {historyRows.map((r) => (
                  <HistoryRowView key={r.key} row={r} />
                ))}
              </div>
              {!ledgerDown && page.entries.length < page.total ? (
                <button
                  type="button"
                  onClick={loadMore}
                  disabled={page.loadingMore}
                  className="mt-2 h-9 w-full rounded-[10px] bg-white/[0.05] text-[13px] text-zinc-300 transition-colors hover:bg-white/[0.08] disabled:cursor-wait disabled:opacity-60"
                >
                  {page.loadingMore
                    ? t("Загружаю…")
                    : t("Показать ещё (осталось {n})", { n: Math.max(0, page.total - page.entries.length) })}
                </button>
              ) : null}
              {page.moreError ? (
                <div className="mt-1.5 text-[12px] text-rose-300/80">
                  {t("Не удалось догрузить проводки: {err}. Нажми «Показать ещё» ещё раз.", { err: page.moreError })}
                </div>
              ) : null}
            </>
          )}
        </Section>

        <Section title={t("Оценка по вызовам, не леджер")}>
          {!usage ? (
            <Empty text={loading ? t("Считаю…") : t("Оценка по вызовам недоступна")} />
          ) : (
            <>
              <div className="mb-2 rounded-[10px] border border-white/[0.06] bg-white/[0.02] px-3 py-2 text-[12px] leading-relaxed text-zinc-500">
                {t("Это оценка по тарифу за вызовы, а не фактические списания — леджер в разделе «История» выше.")}
                {ownerMode ? ` ${t("Касса не ведётся (owner): эти суммы не являются списаниями.")}` : ""}
                {` ${t("Ошибки, бесплатные шаги и снятые резервы показаны как «не списано» (0 кр.) и в «Списания» не входят.")}`}
              </div>
              <div className="mb-2 flex flex-wrap gap-1">
                {USAGE_CHIPS.map((c) => {
                  const active = c.id === estChip;
                  return (
                    <button
                      key={c.id}
                      type="button"
                      onClick={() => setEstChip(c.id)}
                      className="rounded-lg px-2 py-1 text-[13px] transition-colors"
                      style={
                        active
                          ? { background: "rgba(45,212,191,0.16)", color: ACCENT }
                          : { background: "rgba(255,255,255,0.04)", color: "#a1a1aa" }
                      }
                    >
                      {t(c.label)}
                    </button>
                  );
                })}
              </div>
              <div className="mb-2 flex items-center justify-between gap-2 text-[12px] text-zinc-500">
                <span>{t("Оценка по вызовам: {n} кр. — не списание", { n: estimateSpent })}</span>
                <span className="shrink-0">
                  {t("Показано {shown} из {total}", {
                    shown: Math.min(estLimit, estimateRows.length),
                    total: estimateRows.length,
                  })}
                </span>
              </div>
              {estimateRows.length === 0 ? (
                <Empty text={estChip === "all" ? t("Вызовов пока не было") : t("Нет вызовов под этот фильтр")} />
              ) : (
                <>
                  <div className="space-y-1">
                    {estimateVisible.map((r) => (
                      <HistoryRowView key={r.key} row={r} />
                    ))}
                  </div>
                  {estimateRows.length > estLimit ? (
                    <button
                      type="button"
                      onClick={() => setEstLimit((n) => n + ESTIMATE_PAGE)}
                      className="mt-2 h-9 w-full rounded-[10px] bg-white/[0.05] text-[13px] text-zinc-300 transition-colors hover:bg-white/[0.08]"
                    >
                      {t("Показать ещё (осталось {n})", { n: estimateRows.length - estLimit })}
                    </button>
                  ) : null}
                </>
              )}
              {usageRecent.length >= 100 ? (
                <div className="mt-2 text-[11px] text-zinc-600">
                  {t("usage-history отдаёт только последние 100 вызовов; полная история — в леджере.")}
                </div>
              ) : null}
            </>
          )}
        </Section>

        {usage && Object.keys(usage.summary.by_kind).length > 0 ? (
          <Section title={t("Расход по типам")} right={<span className="text-[11px] text-zinc-500">{t("оценка, не леджер")}</span>}>
            <div className="space-y-1">
              {Object.entries(usage.summary.by_kind).map(([kind, it]) => (
                <div key={kind} className="flex items-center gap-2 rounded-[10px] px-2 py-1.5 text-sm hover:bg-white/[0.04]">
                  <span className="flex-1 text-zinc-300">{t(KIND_LABEL[kind] ?? kind)}</span>
                  <span className="text-zinc-500">{t("{n} выз.", { n: it.calls })}</span>
                  <span className="w-20 text-right text-zinc-200">{t("{n} кр.", { n: it.credits })}</span>
                  {showUsd ? <span className="w-20 text-right text-zinc-500">{usd(it.cost_usd)}</span> : null}
                </div>
              ))}
            </div>
          </Section>
        ) : null}

        <Section title={t("Тариф")}>
          <FactoryStyles />
          {(["trial", "factory"] as const).map((g) => (
            <div key={g} className="mb-3">
              <div className="mb-1.5 text-sm text-zinc-400">{t(PLAN_GROUPS[g].title)} <span className="text-zinc-600">· {g === "trial" ? t("разово") : t("в месяц")}</span></div>
              <div className="grid grid-cols-2 gap-2">
                {PLANS.filter((p) => p.group === g).map((p) => {
                  if (g === "factory") return <FactoryMini key={p.id} p={p} current={p.id === CURRENT_PLAN} />;
                  const cur = p.id === CURRENT_PLAN;
                  return (
                    <a key={p.id} href={`/register?plan=${p.id}`} className={card + " block p-2.5 transition-colors duration-200 hover:bg-white/[0.05]"} style={cur ? { borderColor: "rgba(45,212,191,0.5)" } : undefined}>
                      <div className="flex items-baseline justify-between"><span className="text-[14px] text-white">{t(p.name)}</span><span className="text-sm" style={{ color: cur ? ACCENT : "#a1a1aa" }}>{fmtRub(p.price)}</span></div>
                      <ul className="mt-1.5 space-y-0.5 text-[12px] text-zinc-500">{limitRows(p.limits).map(([k, v]) => <li key={k} className="flex justify-between gap-2"><span>{t(k)}</span><span className="text-zinc-300">{k === "Видео" ? t("до {n}", { n: v.replace(/\D/g, "") }) : t(v)}</span></li>)}</ul>
                      {p.perks ? <div className="mt-1.5 text-[12px] text-zinc-500">{p.base ? `${t("Всё из {base} +", { base: t(p.base) })} ` : ""}{p.perks.map((x) => { const tr = t(x); return tr[0].toLowerCase() + tr.slice(1); }).join(", ")}</div> : null}
                      {cur ? <div className="mt-1.5 text-sm" style={{ color: ACCENT }}>{t("Текущий")}</div> : null}
                    </a>
                  );
                })}
              </div>
            </div>
          ))}
        </Section>

        <Section title={t("Расход по моделям")} right={<span className="text-[11px] text-zinc-500">{t("оценка, не леджер")}</span>}>
          {models.length === 0 ? <Empty text={t("Вызовов пока не было")} /> : (
            <div className="space-y-1">
              {models.map((m) => (
                <div key={`${m.provider}:${m.model}`} className="flex items-center gap-2 rounded-[10px] px-2 py-1.5 text-sm hover:bg-white/[0.04]">
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-zinc-300">{m.display_name || m.model}</span>
                    <span className="block truncate text-[11px] text-zinc-600">{t(KIND_LABEL[m.kind] ?? m.kind)} · {m.provider} · {t("{n} выз.", { n: m.calls })}{m.units ? ` · ${m.units.toFixed(m.units < 10 ? 2 : 0)} ${t(m.unit_label)}` : ""}</span>
                  </span>
                  <span className="w-20 text-right text-zinc-200">{t("{n} кр.", { n: m.credits_spent })}</span>
                  {showUsd ? <span className="w-16 text-right text-zinc-500">{usd(m.cost_usd)}</span> : null}
                </div>
              ))}
            </div>
          )}
        </Section>

        {projectsVisible ? (
          <Section title={t("Расход по проектам")} right={<span className="text-[11px] text-zinc-500">{t("оценка, не леджер")}</span>}>
            {projectRows.length === 0 ? <Empty text={t("Текстовых вызовов по проектам нет")} /> : (
              <div className="space-y-1">
                {projectRows.map((p) => (
                  <div key={p.project_id} className="flex items-center gap-2 px-2 py-1.5 text-sm">
                    <span className="min-w-0 flex-1 truncate text-zinc-300">{p.title || t("Проект {id}", { id: p.project_id })}</span>
                    <span className="text-sm text-zinc-500">{t("{n} выз.", { n: p.calls })}</span>
                    <span className="w-16 text-right text-zinc-400">{usd(p.cost_usd)}</span>
                  </div>
                ))}
                <div className="px-2 text-sm text-zinc-600">{t("Только текстовые модели — картинки и видео считаются в «Расход по моделям».")}</div>
              </div>
            )}
          </Section>
        ) : null}
      </PanelShell>
      {cryptoOpen ? (
        <CryptoTopupModal
          onClose={() => setCryptoOpen(false)}
          onCredited={() => {
            reload();
          }}
        />
      ) : null}
    </>
  );
}
