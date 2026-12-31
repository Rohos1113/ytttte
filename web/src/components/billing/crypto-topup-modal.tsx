"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { QRCodeSVG } from "qrcode.react";
import { createPortal } from "react-dom";
import { StatusPill, ACCENT } from "./crypto-ui";
import { CoinIcon } from "./coin-icon";
import { useFormat, useLocale, useT } from "@/i18n/provider";
import type { TFunction } from "@/i18n";

/**
 * Оплата криптой: счёт Bitcart через прокси студии.
 * Контракт ответов — docs/CRYPTO-TOPUP-CONTRACT.md §8.
 * Суммы и кредиты приходят строками, во float их не переводим: числа нужны только
 * для проверки ввода и сортировки, не для арифметики.
 */

export type CryptoMethod = {
  asset: string;
  network: string;
  label: string;
  amount: string;
  address: string;
  uri: string;
  required_confirmations?: number;
  sender_address_required?: boolean;
};

export type CryptoInvoice = {
  id: string;
  status: string;
  amount_usd: string;
  credits: string;
  expires_at?: string | null;
  methods?: CryptoMethod[];
  warning?: string;
  credited_credits?: string | null;
  settled_at?: string | null;
  created_at?: string | null;
  /** Монета и сеть последнего выбранного способа — для иконки в истории. */
  asset?: string | null;
  network?: string | null;
  stale?: boolean;
  updated_at?: string | null;
};

/** Правила пополнения с сервера: курс живёт в настройках кассы, не в браузере. */
type TopupOptions = {
  min_usd: string;
  max_usd: string;
  credits_per_usd: string;
  expiration_min: number;
};

const PRESETS = ["5", "10", "25", "50", "100"];
const POLL_MS = 4000;
/** Сколько прошлых счетов показываем сразу; остальные — по «Показать ещё». */
const HISTORY_PAGE = 6;
/** Статусы, после которых опрашивать нечего. */
const TERMINAL = new Set(["credited", "partial", "expired", "invalid", "error", "refunded"]);
const FAILED = new Set(["partial", "expired", "invalid", "error", "refunded"]);

const norm = (s: string | null | undefined) => (s ?? "").trim().toLowerCase();

/** Сумма для отправки: строка с точкой, 1–2 знака после. Пустая — ввод не принят. */
function normalizeAmount(raw: string): string {
  const s = raw.trim().replace(/\s+/g, "").replace(",", ".").replace(/^\$/, "");
  if (!/^\d{1,7}(\.\d{1,2})?$/.test(s)) return "";
  const n = Number(s);
  if (!Number.isFinite(n) || n <= 0) return "";
  return s;
}

/** Время без зоны считаем UTC (как весь бэкенд), иначе браузер поймёт его как локальное. */
function toDate(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const raw = String(iso).trim();
  if (!raw) return null;
  const normalized = !raw.endsWith("Z") && !/[+-]\d{2}:?\d{2}$/.test(raw) ? `${raw}Z` : raw;
  const d = new Date(normalized);
  return Number.isNaN(d.getTime()) ? null : d;
}

function clockMsk(d: Date): string {
  try {
    return new Intl.DateTimeFormat("ru-RU", {
      timeZone: "Europe/Moscow",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(d);
  } catch {
    const p = (n: number) => String(n).padStart(2, "0");
    return `${p(d.getHours())}:${p(d.getMinutes())}`;
  }
}

function leftLabel(sec: number): string {
  if (sec <= 0) return "00:00";
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  const p = (n: number) => String(n).padStart(2, "0");
  return h > 0 ? `${h}:${p(m)}:${p(s)}` : `${p(m)}:${p(s)}`;
}

/** Дата счёта для истории: день и время в МСК, без секунд и зоны. */
function historyDate(iso: string | null | undefined, locale: "ru" | "en"): string {
  const d = toDate(iso);
  if (!d) return "—";
  try {
    return new Intl.DateTimeFormat(locale === "en" ? "en-US" : "ru-RU", locale === "en"
      ? { timeZone: "Europe/Moscow", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }
      : { timeZone: "Europe/Moscow", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }
    ).format(d);
  } catch {
    return d.toISOString().slice(0, 10);
  }
}

function statusInfo(inv: CryptoInvoice, t: TFunction): { text: string; pill: "успешно" | "ожидает" | "ошибка" } {
  const st = norm(inv.status);
  if (st === "credited") return { text: t("Зачислено, {n} кредитов", { n: inv.credited_credits || inv.credits }), pill: "успешно" };
  if (st === "paid" || st === "confirmed" || st === "unconfirmed")
    return { text: t("Оплата пришла — ждём подтверждение сети"), pill: "ожидает" };
  if (st === "partial") return { text: t("Пришло меньше суммы, разберём вручную"), pill: "ошибка" };
  if (st === "expired") return { text: t("Время оплаты вышло, счёт закрыт"), pill: "ошибка" };
  if (st === "invalid") return { text: t("Счёт недействителен, оплата не принята"), pill: "ошибка" };
  if (st === "refunded") return { text: t("Средства вернули, кредиты не начислены"), pill: "ошибка" };
  if (st === "error") return { text: t("Шлюз не смог провести счёт"), pill: "ошибка" };
  return { text: t("Ждём оплату"), pill: "ожидает" };
}

/** Человеческий текст под статусом: что делать дальше. */
function statusHint(inv: CryptoInvoice, gone: boolean, t: TFunction): string {
  const st = norm(inv.status);
  if (st === "credited") return t("Кредиты уже на балансе, счёт закрыт.");
  if (st === "partial") return t("Пришла только часть суммы. Кредиты пока не начислены — напиши в поддержку и приложи хеш перевода.");
  if (st === "expired") return t("Никто не заплатил вовремя. Если ты уже отправил — напиши в поддержку с хешем перевода, деньги не потеряются.");
  if (st === "invalid") return t("Шлюз отклонил счёт. Начни заново и отправь точную сумму в указанной сети.");
  if (st === "refunded") return t("Перевод ушёл обратно отправителю. Начни заново, если хочешь пополнить.");
  if (st === "error") return t("Ошибка на стороне шлюза. Начни заново — новый счёт обычно создаётся нормально.");
  if (gone) return t("Счёт больше недоступен: возможно, истёк или закрыт. Начни заново.");
  if (st === "paid" || st === "confirmed" || st === "unconfirmed")
    return t("Обычно это секунды или минуты. Кредиты запишутся сами, страницу закрывать не обязательно.");
  return t("Отправь ровно указанную сумму в указанной сети. Кредиты придут сами после подтверждения.");
}

const btnBase = "h-10 rounded-[10px] px-3.5 text-[14px] transition-colors disabled:cursor-not-allowed disabled:opacity-50";
const label = "mb-1.5 text-[12px] uppercase tracking-[0.1em] text-zinc-500";
const mono = "font-mono text-[13px] leading-relaxed text-zinc-200 break-all";
// Карточка внутри модалки: рамка и подложка у всех блоков одни и те же.
const card = "rounded-[10px] border border-white/[0.08] bg-white/[0.03]";

export function CryptoTopupModal({ onClose, onCredited }: { onClose: () => void; onCredited?: () => void }) {
  const t = useT("billing");
  const fmt = useFormat();
  const locale = useLocale();
  const [amount, setAmount] = useState("10");
  const [creating, setCreating] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [options, setOptions] = useState<TopupOptions | null>(null);
  const [history, setHistory] = useState<CryptoInvoice[]>([]);
  const [historyLimit, setHistoryLimit] = useState(HISTORY_PAGE);
  //: Доступен ли приём вообще и почему нет. Причина — с сервера, не выдуманная.
  const [availability, setAvailability] = useState<{ ok: boolean; message?: string } | null>(null);

  const [invoice, setInvoice] = useState<CryptoInvoice | null>(null);
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [pollDead, setPollDead] = useState(false);

  const [copiedKey, setCopiedKey] = useState("");
  const [copyFailed, setCopyFailed] = useState(false);

  const [expiresMs, setExpiresMs] = useState<number | null>(null);
  const [nowMs, setNowMs] = useState(0);

  const notifiedRef = useRef(false);
  // Защита от двойного клика: состояние обновляется не мгновенно, поэтому гасим рефом.
  const creatingRef = useRef(false);

  const statusKey = norm(invoice?.status);

  /** История пополнений: и зачисленные, и истёкшие — иначе «я платил, где деньги» без ответа. */
  const loadHistory = useCallback(async () => {
    try {
      const r = await fetch("/api/billing/topup/crypto", {
        credentials: "same-origin",
        cache: "no-store",
      });
      if (!r.ok) return;
      const data = (await r.json()) as { invoices?: CryptoInvoice[] };
      setHistory(Array.isArray(data?.invoices) ? data.invoices : []);
    } catch {
      /* история не критична для оплаты: молча остаёмся с тем, что есть */
    }
  }, []);

  // Курс и лимиты приходят с сервера: вторая копия курса в JS разошлась бы с кассой.
  // Тот же ответ говорит, доступен ли приём: 503 несёт человеческую причину.
  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const r = await fetch("/api/billing/topup/crypto/options", {
          credentials: "same-origin",
          cache: "no-store",
        });
        if (!r.ok) {
          const message = await readDetail(r, t);
          if (alive) setAvailability({ ok: false, message });
          return;
        }
        const data = (await r.json()) as TopupOptions;
        if (alive && data?.credits_per_usd) {
          setOptions(data);
          setAvailability({ ok: true });
        }
      } catch {
        if (alive) {
          setAvailability({ ok: false, message: t("Не удалось проверить приём крипты — проверь соединение.") });
        }
      }
    })();
    return () => {
      alive = false;
    };
  }, []);

  useEffect(() => {
    void loadHistory();
  }, [loadHistory]);

  const terminal = invoice ? TERMINAL.has(statusKey) : true;
  const failed = invoice ? FAILED.has(statusKey) : false;
  const methods = useMemo(() => invoice?.methods ?? [], [invoice]);
  // Список методов может поменяться после опроса сервера — держим индекс в границах.
  const selIndex = methods.length === 0 ? -1 : Math.min(Math.max(selectedIdx, 0), methods.length - 1);
  const selected = selIndex >= 0 ? methods[selIndex] : null;
  const invoiceId = invoice?.id ?? null;

  // Колбэк только на первый переход в credited: баланс обновляем один раз.
  useEffect(() => {
    if (statusKey !== "credited" || notifiedRef.current) return;
    notifiedRef.current = true;
    void loadHistory();
    onCredited?.();
  }, [statusKey, onCredited, loadHistory]);

  // Счёт живёт в expires_at: показываем обратный отсчёт до времени из ответа.
  useEffect(() => {
    const at = toDate(invoice?.expires_at);
    setExpiresMs(at ? at.getTime() : null);
  }, [invoice?.expires_at]);

  useEffect(() => {
    if (expiresMs == null) return;
    setNowMs(Date.now());
    const t = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(t);
  }, [expiresMs]);

  // Поллинг статуса: каждые 4 с, пока не терминальный статус и не закрыта модалка.
  useEffect(() => {
    if (!invoiceId || terminal || pollDead) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const tick = async () => {
      try {
        const r = await fetch(`/api/billing/topup/crypto/${encodeURIComponent(invoiceId)}`, {
          credentials: "same-origin",
          cache: "no-store",
        });
        if (!alive) return;
        if (r.ok) {
          const data = (await r.json()) as { invoice?: CryptoInvoice | null };
          if (alive && data?.invoice) setInvoice(data.invoice);
        } else if (r.status === 404) {
          // Счёт удалён или чужой — дальше опрашивать бессмысленно.
          setPollDead(true);
          return;
        }
      } catch {
        /* сеть моргнула — попробуем ещё через 4 с */
      }
      if (alive) timer = setTimeout(tick, POLL_MS);
    };
    timer = setTimeout(tick, POLL_MS);
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
    };
  }, [invoiceId, terminal, pollDead]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    if (!copiedKey) return;
    const t = setTimeout(() => setCopiedKey(""), 2000);
    return () => clearTimeout(t);
  }, [copiedKey]);

  const copyValue = useCallback(async (key: string, text: string) => {
    if (!text) return;
    setCopyFailed(false);
    if (!navigator.clipboard) {
      setCopyFailed(true);
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
    } catch {
      setCopyFailed(true);
    }
  }, []);

  async function readDetail(r: Response, t: TFunction): Promise<string> {
    try {
      const data = (await r.json()) as { detail?: unknown };
      const d = data?.detail;
      if (typeof d === "string" && d.trim()) return d.trim();
      if (Array.isArray(d) && d.length > 0) return t("Сервер не принял данные — проверь сумму.");
    } catch {
      /* ответ не JSON */
    }
    if (r.status === 400) return t("Сервер не принял сумму. Проверь лимиты и попробуй снова.");
    if (r.status === 429) return t("Слишком много открытых счетов — дождись оплаты или истечения старых.");
    if (r.status === 503) return t("Приём крипты сейчас недоступен. Попробуй позже.");
    if (r.status === 502) return t("Шлюз оплаты не отвечает. Попробуй ещё раз через минуту.");
    return t("Не получилось создать счёт (код {code}). Попробуй ещё раз.", { code: r.status });
  }

  async function createInvoice() {
    if (creatingRef.current) return;
    const clean = normalizeAmount(amount);
    if (!clean) {
      setFormError(t("Введи сумму в долларах — целые или с копейками, например 10 или 12.50"));
      return;
    }
    creatingRef.current = true;
    setCreating(true);
    setFormError(null);
    try {
      const r = await fetch("/api/billing/topup/crypto", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ amount_usd: clean }),
      });
      if (!r.ok) {
        setFormError(await readDetail(r, t));
        return;
      }
      const data = (await r.json()) as { invoice?: CryptoInvoice | null };
      if (!data?.invoice) {
        setFormError(t("Сервер не вернул счёт. Попробуй ещё раз."));
        return;
      }
      notifiedRef.current = false;
      setPollDead(false);
      setSelectedIdx(0);
      setInvoice(data.invoice);
      void loadHistory();
    } catch {
      setFormError(t("Сеть не ответила — проверь соединение и попробуй снова."));
    } finally {
      creatingRef.current = false;
      setCreating(false);
    }
  }

  function restart() {
    notifiedRef.current = false;
    setInvoice(null);
    setPollDead(false);
    setSelectedIdx(0);
    setFormError(null);
    setCopiedKey("");
    setCopyFailed(false);
  }

  const expiresAt = toDate(invoice?.expires_at);
  const leftSec = expiresMs != null && nowMs > 0 ? Math.max(0, Math.round((expiresMs - nowMs) / 1000)) : null;
  const expiredLocally = leftSec === 0;
  const info = invoice ? statusInfo(invoice, t) : null;

  // Сколько кредитов даст введённая сумма — по курсу с сервера, до оплаты.
  // Округление вниз: обещать больше, чем зачислит касса, нельзя.
  const creditsPreview = useMemo(() => {
    if (!options) return null;
    const clean = normalizeAmount(amount);
    const rate = Number(options.credits_per_usd);
    if (!clean || !Number.isFinite(rate) || rate <= 0) return null;
    const credits = Math.floor(Number(clean) * rate);
    return credits > 0 ? credits : null;
  }, [amount, options]);

  const warning =
    invoice?.warning?.trim() ||
    (selected
      ? t("Отправляй только {coin} в сети {network}. Другая монета или сеть — деньги потеряются.", {
          coin: selected.label || selected.asset,
          network: selected.network || t("как указано"),
        })
      : t("Отправляй только ту монету и в той сети, что указаны в счёте. Иначе деньги потеряются."));

  // Портал: панель «Оплата» живёт с CSS-трансформом, и fixed-модалка внутри неё
  // позиционировалась бы по панели, а не по окну.
  const modal = (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={t("Пополнение криптой")}
      className="fixed inset-0 z-[120] flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className="flex max-h-[calc(100vh-32px)] w-full max-w-[520px] flex-col overflow-hidden rounded-[14px] border border-white/[0.08] bg-[#141417] shadow-2xl"
        style={{ fontFamily: "Rubik, sans-serif" }}
      >
        <div className="flex items-center justify-between border-b border-white/[0.06] px-4 py-3">
          <div className="flex items-center gap-2">
            <span className="text-[17px] font-medium text-white">{t("Пополнить криптой")}</span>
            {invoice && info ? <StatusPill s={info.pill} /> : null}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label={t("Закрыть")}
            className="flex h-8 w-8 items-center justify-center rounded-lg text-[18px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-white"
          >
            ×
          </button>
        </div>

        <div className="min-h-0 flex-1 space-y-2.5 overflow-y-auto px-4 py-4">
          {!invoice ? (
            <>
              <div>
                <div className={label}>{t("Сумма пополнения")}</div>
                <div className="flex flex-wrap gap-2">
                  {PRESETS.map((v) => {
                    const on = normalizeAmount(amount) === v;
                    return (
                      <button
                        key={v}
                        type="button"
                        disabled={creating}
                        onClick={() => {
                          setAmount(v);
                          setFormError(null);
                        }}
                        className="h-9 rounded-[10px] px-3 text-[14px] transition-colors disabled:cursor-not-allowed disabled:opacity-60"
                        style={
                          on
                            ? { background: "rgba(45,212,191,0.16)", color: ACCENT }
                            : { background: "rgba(255,255,255,0.05)", color: "#d4d4d8" }
                        }
                      >
                        ${v}
                      </button>
                    );
                  })}
                </div>
              </div>

              <div>
                <label className={label} htmlFor="crypto-amount">
                  {t("Своя сумма, $")}
                </label>
                <input
                  id="crypto-amount"
                  value={amount}
                  onChange={(e) => {
                    setAmount(e.target.value);
                    setFormError(null);
                  }}
                  inputMode="decimal"
                  placeholder={t("например 15")}
                  disabled={creating}
                  className="h-10 w-full rounded-[10px] border border-white/[0.08] bg-white/[0.04] px-3 text-[15px] text-white outline-none placeholder:text-zinc-600 focus:border-teal-400/40 disabled:opacity-60"
                />
                <div className="mt-1.5 flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-[12px]">
                  <span className="text-zinc-600">
                    {options
                      ? t("Курс: $1 = {rate} кредитов", { rate: options.credits_per_usd })
                      : t("Курс и лимиты проверит сервер")}
                  </span>
                  {creditsPreview != null ? (
                    <span className="text-teal-300/80">
                      {t("получишь {n} кредитов", { n: fmt.number(creditsPreview) })}
                    </span>
                  ) : null}
                </div>
                {options ? (
                  <div className="mt-0.5 text-[12px] text-zinc-600">
                    {t("Сумма от ${min} до ${max}", { min: options.min_usd, max: options.max_usd })}
                  </div>
                ) : null}
              </div>

              {availability && !availability.ok ? (
                <div className="rounded-[10px] border border-amber-400/25 bg-amber-400/[0.08] px-3 py-2 text-[13px] leading-relaxed text-amber-100">
                  {availability.message || t("Приём крипты сейчас недоступен.")}
                </div>
              ) : null}

              {formError ? (
                <div className="rounded-[10px] border border-red-400/25 bg-red-400/[0.08] px-3 py-2 text-[13px] text-red-200">
                  {formError}
                </div>
              ) : null}

              {history.length > 0 ? (
                <div>
                  <div className="mb-1.5 flex items-baseline justify-between gap-2">
                    <span className="text-[12px] uppercase tracking-[0.1em] text-zinc-500">{t("Прошлые пополнения")}</span>
                    <span className="shrink-0 text-[11px] text-zinc-600">
                      {t("показано {shown} из {total}", { shown: Math.min(historyLimit, history.length), total: history.length })}
                    </span>
                  </div>
                  <div className="space-y-1.5">
                    {history.slice(0, historyLimit).map((h) => {
                      const hInfo = statusInfo(h, t);
                      return (
                        <button
                          key={h.id}
                          type="button"
                          onClick={() => {
                            // Старый зачисленный счёт не должен повторно дёргать
                            // обновление баланса: notifiedRef гасит колбэк.
                            notifiedRef.current = h.status === "credited";
                            setPollDead(false);
                            setSelectedIdx(0);
                            setInvoice(h);
                          }}
                          className={card + " flex w-full items-center gap-2 px-3 py-2 text-left transition-colors hover:bg-white/[0.05]"}
                        >
                          <CoinIcon asset={h.asset} network={h.network} size={18} />
                          <span className="min-w-0 flex-1">
                            <span className="block text-[13px] text-zinc-200">
                              ${h.amount_usd} · {historyDate(h.created_at || h.settled_at, locale)}
                            </span>
                            <span className="block truncate text-[11px] text-zinc-500">{hInfo.text}</span>
                          </span>
                          <StatusPill s={hInfo.pill} />
                        </button>
                      );
                    })}
                  </div>
                  {history.length > HISTORY_PAGE ? (
                    <button
                      type="button"
                      onClick={() =>
                        setHistoryLimit((n) => (n >= history.length ? HISTORY_PAGE : Math.min(history.length, n + HISTORY_PAGE)))
                      }
                      className="mt-1.5 h-8 w-full rounded-[10px] bg-white/[0.05] text-[12px] text-zinc-300 transition-colors hover:bg-white/[0.08]"
                    >
                      {historyLimit >= history.length
                        ? t("Свернуть")
                        : t("Показать ещё (осталось {n})", { n: history.length - historyLimit })}
                    </button>
                  ) : null}
                  <div className="mt-1.5 text-[11px] leading-relaxed text-zinc-600">
                    {t("Зачисленные пополнения также видны в истории проводок в панели «Оплата».")}
                  </div>
                </div>
              ) : null}

              <div className="flex gap-2 pt-1">
                <button
                  type="button"
                  onClick={createInvoice}
                  disabled={creating || !normalizeAmount(amount) || availability?.ok === false}
                  className={btnBase + " font-medium"}
                  style={{ background: "rgba(45,212,191,0.16)", color: ACCENT }}
                >
                  {creating ? t("Создаю счёт…") : t("Продолжить")}
                </button>
                <button type="button" onClick={onClose} className={btnBase + " text-zinc-300 hover:bg-white/[0.06]"}>
                  {t("Отмена")}
                </button>
              </div>
            </>
          ) : (
            <>
              <div className={card + " p-3"}>
                <div className="text-sm text-zinc-500">
                  {t("Счёт на ${amount} · {credits} кредитов", { amount: invoice.amount_usd, credits: invoice.credits })}
                </div>
                <div className="mt-1 text-[15px] text-zinc-200">{info?.text}</div>
                <div className="mt-1.5 text-[12.5px] leading-relaxed text-zinc-500">{statusHint(invoice, pollDead, t)}</div>
                {invoice.stale ? (
                  <div className="mt-1.5 text-[12px] text-amber-200/70">
                    {t("Данные могли устареть: сервер не смог обновить статус, показываю последнее известное.")}
                  </div>
                ) : null}
              </div>

              {statusKey === "credited" ? (
                <div className="rounded-[10px] border border-teal-400/25 bg-teal-400/[0.08] px-3 py-2 text-[13px] text-teal-100">
                  {t("Зачислено {n} кредитов. Баланс в панели уже обновлён.", { n: invoice.credited_credits || invoice.credits })}
                </div>
              ) : failed ? (
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    onClick={restart}
                    className={btnBase + " font-medium"}
                    style={{ background: "rgba(45,212,191,0.16)", color: ACCENT }}
                  >
                    {t("Начать заново")}
                  </button>
                  <button type="button" onClick={onClose} className={btnBase + " text-zinc-300 hover:bg-white/[0.06]"}>
                    {t("Закрыть")}
                  </button>
                </div>
              ) : null}

              {!terminal && methods.length === 0 ? (
                <div className="rounded-[10px] border border-amber-400/25 bg-amber-400/[0.07] px-3 py-2 text-[13px] text-amber-100">
                  {t("Шлюз не вернул ни одного способа оплаты. Обнови статус или начни заново.")}
                </div>
              ) : null}

              {!terminal || statusKey === "credited" ? (
                <>
                  {!terminal ? (
                    <>
                      {methods.length > 0 ? (
                        <div>
                          <div className={label}>{t("Чем платить")}</div>
                          <div className="space-y-1.5" role="radiogroup" aria-label={t("Способ оплаты")}>
                            {methods.map((m, i) => {
                              const on = i === selIndex;
                              return (
                                <button
                                  key={`${m.asset}:${m.network}:${m.address}:${i}`}
                                  type="button"
                                  role="radio"
                                  aria-checked={on}
                                  onClick={() => setSelectedIdx(i)}
                                  className={
                                    card +
                                    " flex w-full items-center gap-2.5 px-3 py-2 text-left transition-colors hover:bg-white/[0.05]"
                                  }
                                  style={on ? { borderColor: "rgba(45,212,191,0.5)" } : undefined}
                                >
                                  <span
                                    className="flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full border"
                                    style={{ borderColor: on ? ACCENT : "#52525b" }}
                                  >
                                    {on ? <span className="h-2 w-2 rounded-full" style={{ background: ACCENT }} /> : null}
                                  </span>
                                  <CoinIcon asset={m.asset} network={m.network} />
                                  <span className="min-w-0 flex-1">
                                    <span className="block truncate text-[14px] text-zinc-200">
                                      {m.label || `${m.asset} (${m.network})`}
                                    </span>
                                    <span className="block truncate text-[11px] text-zinc-500">
                                      {m.network || t("сеть не указана")}
                                    </span>
                                  </span>
                                  <span className="shrink-0 text-right text-[13px] text-zinc-200">
                                    {m.amount} {m.asset?.toUpperCase()}
                                  </span>
                                </button>
                              );
                            })}
                          </div>
                        </div>
                      ) : null}

                      {selected ? (
                        <>
                          <div className="rounded-[10px] border border-amber-400/25 bg-amber-400/[0.07] px-3 py-2.5 text-[14px] font-medium leading-relaxed text-amber-100">
                            {warning}
                          </div>

                          {selected.sender_address_required ? (
                            <div className="rounded-[10px] border border-amber-400/30 bg-amber-400/[0.08] px-3 py-2 text-[12.5px] leading-relaxed text-amber-100">
                              {t("Этот способ требует адрес отправителя: платите только со своего кошелька. При оплате из обменника или чужого кошелька платёж может не найтись автоматически — тогда пиши в поддержку с хешем перевода.")}
                            </div>
                          ) : null}

                          <div className="flex flex-col gap-2.5 sm:flex-row sm:items-start">
                            <div className="min-w-0 flex-1 space-y-2.5">
                              <div>
                                <div className={label + " flex items-center gap-1.5"}>
                                  <CoinIcon asset={selected.asset} network={selected.network} size={16} />
                                  <span>{t("Адрес получателя")}</span>
                                </div>
                                <div className={card + " px-3 py-2.5"}>
                                  <div className={mono}>{selected.address}</div>
                                  <div className="mt-2 flex flex-wrap items-center gap-2">
                                    <button
                                      type="button"
                                      onClick={() => copyValue("address", selected.address)}
                                      className="h-8 rounded-[8px] px-2.5 text-[13px] transition-colors"
                                      style={{ background: "rgba(45,212,191,0.16)", color: ACCENT }}
                                    >
                                      {copiedKey === "address" ? t("Скопировано") : t("Скопировать адрес")}
                                    </button>
                                    <span className="text-[12px] text-zinc-500">
                                      {t("Сумма: {amount} {asset}", { amount: selected.amount, asset: selected.asset?.toUpperCase() ?? "" })}
                                    </span>
                                  </div>
                                </div>
                              </div>

                              {selected.uri ? (
                                <details className={card + " px-3 py-2.5"}>
                                  <summary className="cursor-pointer select-none text-[12.5px] text-zinc-400">
                                    {t("Ссылка для кошелька — если платишь вручную")}
                                  </summary>
                                  <div className="mt-2 break-all font-mono text-[12px] text-zinc-300">{selected.uri}</div>
                                  <button
                                    type="button"
                                    onClick={() => copyValue("uri", selected.uri)}
                                    className="mt-2 h-8 rounded-[8px] px-2.5 text-[13px] transition-colors"
                                    style={{ background: "rgba(45,212,191,0.16)", color: ACCENT }}
                                  >
                                    {copiedKey === "uri" ? t("Скопировано") : t("Скопировать ссылку")}
                                  </button>
                                </details>
                              ) : null}
                            </div>

                            <div className="shrink-0 rounded-[10px] border border-dashed border-white/[0.12] bg-white/[0.02] px-3 py-3 text-center">
                              <div className="text-[12px] uppercase tracking-[0.1em] text-zinc-500">QR</div>
                              <div className="mt-2 flex justify-center rounded-[8px] bg-white p-2">
                                <QRCodeSVG
                                  value={selected.uri || selected.address}
                                  size={152}
                                  level="M"
                                  bgColor="#ffffff"
                                  fgColor="#000000"
                                />
                              </div>
                              <div className="mt-1.5 text-[11.5px] text-zinc-500">{t("Наведи камеру кошелька.")}</div>
                              {selected.network === "tron" && selected.asset !== "trx" ? (
                                <div className="mt-1.5 text-[11.5px] leading-snug text-amber-200/90">
                                  {t("QR содержит только адрес. В кошельке выбери USDT (TRC-20), а не TRX.")}
                                </div>
                              ) : null}
                            </div>
                          </div>
                        </>
                      ) : null}

                      {copyFailed ? (
                        <div className="text-[12px] text-amber-200/80">
                          {t("Не вышло скопировать автоматически — выдели текст и скопируй вручную.")}
                        </div>
                      ) : null}

                      {expiresAt ? (
                        <div className="flex items-center justify-between gap-2 rounded-[10px] px-1 text-[13px]">
                          <span className="text-zinc-500">{t("Оплатить до {time} (МСК)", { time: clockMsk(expiresAt) })}</span>
                          <span className="font-mono text-[15px]" style={{ color: expiredLocally ? "#f87171" : "#e4e4e7" }}>
                            {leftSec != null ? leftLabel(leftSec) : "—"}
                          </span>
                        </div>
                      ) : null}

                      {expiredLocally && !terminal ? (
                        <div className="text-[12px] text-amber-200/80">
                          {t("Время вышло. Если ты уже отправил — ждём подтверждение сети, счёт закроется сам.")}
                        </div>
                      ) : null}

                      <div className="flex flex-wrap gap-2 pt-1">
                        <button type="button" onClick={restart} className={btnBase + " text-zinc-300 hover:bg-white/[0.06]"}>
                          {t("Начать заново")}
                        </button>
                        <button type="button" onClick={onClose} className={btnBase + " text-zinc-300 hover:bg-white/[0.06]"}>
                          {t("Закрыть")}
                        </button>
                      </div>
                    </>
                  ) : (
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        onClick={restart}
                        className={btnBase + " font-medium"}
                        style={{ background: "rgba(45,212,191,0.16)", color: ACCENT }}
                      >
                        {t("Начать заново")}
                      </button>
                      <button type="button" onClick={onClose} className={btnBase + " text-zinc-300 hover:bg-white/[0.06]"}>
                        {t("Готово")}
                      </button>
                    </div>
                  )}
                </>
              ) : null}

              <div className="text-[11px] text-zinc-600">
                {t("Счёт {id}", { id: invoice.id.slice(0, 8) })}
                {methods.length > 0 ? ` ${t("· способов оплаты: {n}", { n: methods.length })}` : ""}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );

  // На сервере (SSR/пререндер) `document` нет: портал возможен только в браузере.
  if (typeof document === "undefined") return null;
  return createPortal(modal, document.body);
}
