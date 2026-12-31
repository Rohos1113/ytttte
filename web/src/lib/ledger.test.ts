import assert from "node:assert/strict";
import { test } from "node:test";

import {
  FALLBACK_CHIPS,
  LEDGER_CHIPS,
  LEDGER_KIND_RU,
  adminLedgerAmount,
  adminLedgerBalanceAfter,
  adminLedgerProject,
  adminLedgerSource,
  balanceEntryToRow,
  buildLedgerUrl,
  chipServerKind,
  creditsFromMicro,
  fallbackRowMatchesChip,
  fetchLedger,
  ledgerEntryMatchesChip,
  ledgerEntryToRow,
  ledgerGroup,
  ledgerKindLabel,
  ledgerMode,
  mskParts,
  normalizeLedgerEntry,
  normalizeLedgerSummary,
  parseLedgerResponse,
  LedgerHttpError,
  usageRowClass,
  usageRowMatchesChip,
  usageRowToRow,
  type LedgerEntry,
  type LedgerResponse,
  type UsageRowLike,
} from "./ledger.ts";

const entry = (over: Partial<LedgerEntry> = {}): LedgerEntry => ({
  id: "e1",
  kind: "settle",
  delta_micro: -12_500_000,
  delta_credits: "12.50",
  memo: "шаг n_img_pr",
  project_id: 7,
  project_title: "Ролик про кота",
  step_code: "n_img_pr",
  ref_table: "llm_calls+media_calls",
  created_at: "2026-12-30T12:00:00Z",
  balance_after_micro: 398_750_000,
  status: "charged",
  ...over,
});

/* ─────────────── подписи и группы ─────────────── */

test("LEDGER_KIND_RU знает реальные kind, а не старые accrual/debit", () => {
  for (const kind of ["topup", "settle", "release", "refund", "promo", "adjust"]) {
    assert.equal(typeof LEDGER_KIND_RU[kind], "string", `нет подписи для ${kind}`);
    assert.notEqual(LEDGER_KIND_RU[kind], kind, `подпись для ${kind} осталась сырой`);
  }
  assert.equal(ledgerKindLabel("settle"), "Списание");
  assert.equal(ledgerKindLabel("release"), "Резерв снят");
  assert.equal(ledgerKindLabel("promo"), "Бонус");
  assert.equal(ledgerKindLabel("adjust"), "Корректировка");
  assert.equal(ledgerKindLabel(""), "Операция");
  assert.equal(ledgerKindLabel("weird_kind"), "weird_kind");
});

test("группы: release/refund/adjust — не списания, promo — бонус, topup — пополнение", () => {
  assert.equal(ledgerGroup("settle"), "spend");
  assert.equal(ledgerGroup("topup"), "topup");
  assert.equal(ledgerGroup("promo"), "bonus");
  assert.equal(ledgerGroup("release"), "returns");
  assert.equal(ledgerGroup("refund"), "returns");
  assert.equal(ledgerGroup("adjust"), "returns");
  assert.equal(ledgerGroup("unknown"), "other");
});

test("чипсы: «Списания» — только settle; возвраты и резервы — отдельная группа", () => {
  assert.equal(ledgerEntryMatchesChip({ kind: "settle" }, "spend"), true);
  assert.equal(ledgerEntryMatchesChip({ kind: "release" }, "spend"), false);
  assert.equal(ledgerEntryMatchesChip({ kind: "refund" }, "spend"), false);
  assert.equal(ledgerEntryMatchesChip({ kind: "promo" }, "spend"), false);
  assert.equal(ledgerEntryMatchesChip({ kind: "topup" }, "spend"), false);

  assert.equal(ledgerEntryMatchesChip({ kind: "release" }, "returns"), true);
  assert.equal(ledgerEntryMatchesChip({ kind: "refund" }, "returns"), true);
  assert.equal(ledgerEntryMatchesChip({ kind: "adjust" }, "returns"), true);
  assert.equal(ledgerEntryMatchesChip({ kind: "settle" }, "returns"), false);

  for (const chip of LEDGER_CHIPS) {
    assert.equal(ledgerEntryMatchesChip({ kind: "settle" }, chip.id), chip.id === "all" || chip.id === "spend");
  }
  assert.equal(LEDGER_CHIPS.map((c) => c.label).join("|"), "Все|Списания|Пополнения|Бонусы|Возвраты и резервы");
});

test("серверный kind-параметр: CSV для группы возвратов, пусто для «Все»", () => {
  assert.equal(chipServerKind("all"), undefined);
  assert.equal(chipServerKind("spend"), "settle");
  assert.equal(chipServerKind("topup"), "topup");
  assert.equal(chipServerKind("bonus"), "promo");
  assert.equal(chipServerKind("returns"), "refund,release,adjust");
  // fallback-чип «Не списано» не уходит на сервер: там kind-фильтра нет
  assert.equal(chipServerKind("not_charged"), undefined);
  assert.deepEqual(
    FALLBACK_CHIPS.map((c) => c.label),
    ["Все", "Списания", "Пополнения", "Бонусы", "Возвраты и резервы", "Не списано"],
  );
});

/* ─────────────── строки леджера ─────────────── */

test("списание: знак из delta_micro, delta_credits без знака, сумма «−12.50»", () => {
  const row = ledgerEntryToRow(entry());
  assert.equal(row.sign, -1);
  assert.equal(row.amount, "−12.50");
  assert.equal(row.title, "Списание");
  assert.equal(row.statusText, "списано");
  assert.equal(row.tone, "ok");
  assert.equal(row.group, "spend");
  assert.equal(row.day, "30.12");
  assert.equal(row.time, "15:00");
  assert.match(row.subtitle, /Ролик про кота/);
  assert.match(row.subtitle, /шаг n_img_pr/);
  assert.match(row.subtitle, /Шаги конвейера/);
  assert.match(row.subtitle, /остаток после 398,75 кр/);
});

test("delta_credits со знаком не дублирует знак: сумма не «−−12»", () => {
  const row = ledgerEntryToRow(entry({ delta_micro: -5_210_000, delta_credits: "-5.21" }));
  assert.equal(row.amount, "−5.21");
  const plus = ledgerEntryToRow(entry({ kind: "topup", delta_micro: 1_000_000_000, delta_credits: "+1000", status: "topup" }));
  assert.equal(plus.amount, "+1000");
  assert.equal(plus.sign, 1);
});

test("пополнение: «зачислено», источник и memo; промо и резерв — нулевые, не списания", () => {
  const topup = ledgerEntryToRow(
    entry({
      kind: "topup",
      delta_micro: 300_000_000,
      delta_credits: "300",
      memo: "Крипто-пополнение $10",
      project_id: null,
      project_title: null,
      step_code: null,
      ref_table: "crypto_invoices",
      balance_after_micro: 4_300_000_000,
      status: "topup",
    }),
  );
  assert.equal(topup.title, "Пополнение");
  assert.equal(topup.statusText, "зачислено");
  assert.equal(topup.amount, "+300");
  assert.equal(topup.group, "topup");
  assert.match(topup.subtitle, /Крипто-пополнение/);
  assert.doesNotMatch(topup.subtitle, /Проект|шаг/);

  const promo = ledgerEntryToRow(entry({ kind: "promo", delta_micro: 0, delta_credits: "0", status: "free" }));
  assert.equal(promo.title, "Бонус");
  assert.equal(promo.statusText, "бесплатно");
  assert.equal(promo.amount, "0");
  assert.equal(promo.sign, 0);
  assert.equal(promo.group, "bonus");

  const release = ledgerEntryToRow(entry({ kind: "release", delta_micro: 0, delta_credits: "0", status: "released" }));
  assert.equal(release.title, "Резерв снят");
  assert.equal(release.statusText, "не списано");
  assert.equal(release.amount, "0");
  assert.equal(release.group, "returns");
});

test("возврат и корректировка: подписи и знак из delta_micro", () => {
  const refund = ledgerEntryToRow(entry({ kind: "refund", delta_micro: 50_000_000, delta_credits: "50", status: "refunded" }));
  assert.equal(refund.title, "Возврат");
  assert.equal(refund.amount, "+50");
  assert.equal(refund.statusText, "возвращено");
  assert.equal(refund.group, "returns");

  const adjust = ledgerEntryToRow(entry({ kind: "adjust", delta_micro: -20_000_000, delta_credits: "20", status: "adjusted" }));
  assert.equal(adjust.title, "Корректировка");
  assert.equal(adjust.amount, "−20");
  assert.equal(adjust.statusText, "корректировка");
});

test("неизвестный kind не теряется: показывается сырым и попадает только в «Все»", () => {
  const row = ledgerEntryToRow(entry({ kind: "mystery", delta_micro: 0 }));
  assert.equal(row.title, "mystery");
  assert.equal(row.group, "other");
  assert.equal(ledgerEntryMatchesChip({ kind: "mystery" }, "spend"), false);
});

test("подпись не дублирует шаг и memo", () => {
  const row = ledgerEntryToRow(entry());
  const occurrences = row.subtitle.split("n_img_pr").length - 1;
  assert.equal(occurrences, 1, `шаг повторился в подписи: ${row.subtitle}`);
});

/* ─────────────── MСК и даты ─────────────── */

test("mskParts переводит UTC в МСК и терпит пустоту/мусор", () => {
  assert.deepEqual(mskParts("2026-12-30T23:30:00Z"), { day: "31.12", time: "02:30" });
  assert.deepEqual(mskParts("2026-12-30T12:00:00+03:00"), { day: "30.12", time: "12:00" });
  assert.deepEqual(mskParts(null), { day: "—", time: "" });
  assert.deepEqual(mskParts("not-a-date"), { day: "—", time: "" });
  assert.deepEqual(mskParts("2026-12-30T23:30:00Z", "en"), { day: "Dec 31", time: "02:30" });
});

/* ─────────────── fallback: usage-history ─────────────── */

const usage = (over: Partial<UsageRowLike> = {}): UsageRowLike => ({
  id: "u1",
  created_at: "2026-12-30T12:00:00Z",
  kind: "llm",
  model: "gpt-6",
  provider: "kie",
  description: "Сцена 1",
  units_label: "",
  credits_delta: "-5.21",
  credits_delta_micro: -5_210_000,
  cost_usd: 0.0173,
  status: "ok",
  ...over,
});

test("ошибка/бесплатно/резерв/без цены — не списания, даже если знак отрицательный", () => {
  const err = usageRowClass(usage({ status: "error", credits_delta: "-0.50", credits_delta_micro: -500_000 }));
  assert.equal(err.group, "not_charged");
  assert.equal(err.reason, "error");

  const free = usageRowClass(usage({ kind: "promo", status: "ok", credits_delta: "0", credits_delta_micro: 0 }));
  assert.equal(free.group, "bonus");

  const freeFlag = usageRowClass(usage({ status: "ok", charge_reason: "free_tier", charged: false }));
  assert.equal(freeFlag.group, "bonus");

  const released = usageRowClass(usage({ kind: "release", status: "ok", credits_delta: "-5.21", credits_delta_micro: -5_210_000 }));
  assert.equal(released.group, "not_charged");
  assert.equal(released.reason, "released");

  const releasedFlag = usageRowClass(usage({ status: "cancelled", charge_reason: "not_charged_released", charged: false }));
  assert.equal(releasedFlag.group, "not_charged");
  assert.equal(releasedFlag.reason, "released");

  const unpriced = usageRowClass(usage({ charge_reason: "not_charged_unpriced", charged: false }));
  assert.equal(unpriced.group, "not_charged");
  assert.equal(unpriced.reason, "unpriced");

  const owner = usageRowClass(usage({ charge_reason: "not_charged_owner", charged: false }));
  assert.equal(owner.group, "not_charged");
  assert.equal(owner.reason, "owner");
});

test("успешный вызов с минусом — списание (оценка); ноль кредитов — не списание", () => {
  assert.equal(usageRowClass(usage()).group, "spend");
  assert.equal(usageRowClass(usage({ charge_reason: "charged" })).group, "spend");
  assert.equal(usageRowClass(usage({ credits_delta: "0", credits_delta_micro: 0 })).group, "not_charged");
  assert.equal(usageRowClass(usage({ credits_delta: "0", credits_delta_micro: 0 })).reason, "zero");
});

test("usageRowToRow: ошибка показывает 0 и «не списано: ошибка», а не минус", () => {
  const row = usageRowToRow(usage({ status: "error", credits_delta: "-0.50", credits_delta_micro: -500_000 }));
  assert.equal(row.amount, "0");
  assert.equal(row.sign, 0);
  assert.equal(row.statusText, "не списано: ошибка");
  assert.equal(row.statusShort, "ошибка");
  assert.equal(row.tone, "bad");
  assert.equal(row.group, "not_charged");
  assert.match(row.subtitle, /Текст/);
  assert.match(row.subtitle, /gpt-6/);

  const ok = usageRowToRow(usage());
  assert.equal(ok.amount, "−5.21");
  assert.equal(ok.sign, -1);
  assert.equal(ok.statusText, "списание (оценка)");
  assert.equal(ok.statusShort, "оценка");

  const promo = usageRowToRow(usage({ kind: "promo", description: "Бесплатный шаг", credits_delta: "0", credits_delta_micro: 0 }));
  assert.equal(promo.amount, "0");
  assert.equal(promo.statusText, "бесплатно");
  assert.equal(promo.group, "bonus");

  const release = usageRowToRow(usage({ kind: "release", status: "ok", credits_delta: "-5.21" }));
  assert.equal(release.amount, "0");
  assert.equal(release.statusText, "не списано: резерв снят");

  const topup = usageRowToRow(usage({ kind: "topup", description: "Крипто-пополнение", credits_delta: "+1000", credits_delta_micro: 1_000_000_000 }));
  assert.equal(topup.amount, "+1000");
  assert.equal(topup.group, "topup");
});

test("чипсы оценки: «Списания» не берут ошибки/бонусы/резервы; «Не списано» — берут", () => {
  const err = usage({ status: "error" });
  const ok = usage();
  const promo = usage({ kind: "promo" });
  const release = usage({ kind: "release" });

  assert.equal(usageRowMatchesChip(ok, "spend"), true);
  assert.equal(usageRowMatchesChip(err, "spend"), false);
  assert.equal(usageRowMatchesChip(promo, "spend"), false);
  assert.equal(usageRowMatchesChip(release, "spend"), false);

  assert.equal(usageRowMatchesChip(err, "not_charged"), true);
  assert.equal(usageRowMatchesChip(release, "not_charged"), true);
  assert.equal(usageRowMatchesChip(ok, "not_charged"), false);

  assert.equal(usageRowMatchesChip(promo, "bonus"), true);
  for (const row of [err, ok, promo, release]) {
    assert.equal(usageRowMatchesChip(row, "all"), true);
  }
});

test("fallback-чипсы: снятый резерв виден в «Возвратах и резервах», но не в «Списаниях»", () => {
  const release = usageRowToRow(usage({ kind: "release", status: "ok", credits_delta: "-5.21" }));
  const err = usageRowToRow(usage({ status: "error" }));
  const ok = usageRowToRow(usage());
  assert.equal(fallbackRowMatchesChip(release, "returns"), true);
  assert.equal(fallbackRowMatchesChip(release, "not_charged"), true);
  assert.equal(fallbackRowMatchesChip(release, "spend"), false);
  assert.equal(fallbackRowMatchesChip(err, "spend"), false);
  assert.equal(fallbackRowMatchesChip(err, "not_charged"), true);
  assert.equal(fallbackRowMatchesChip(ok, "spend"), true);
  assert.equal(fallbackRowMatchesChip(ok, "all"), true);

  const balanceRelease = balanceEntryToRow({ kind: "release", delta_micro: 0, delta_credits: "0" });
  assert.equal(fallbackRowMatchesChip(balanceRelease, "returns"), true);
});

test("balance.entries как fallback: kind и знак читаются, как у леджера", () => {
  const topup = balanceEntryToRow({
    kind: "topup",
    delta_micro: 1_000_000_000,
    delta_credits: "1000",
    memo: "Крипто-пополнение $10",
    created_at: "2026-12-10T10:00:00Z",
  });
  assert.equal(topup.amount, "+1000");
  assert.equal(topup.group, "topup");
  assert.equal(topup.title, "Пополнение");

  const settle = balanceEntryToRow({ kind: "settle", delta_micro: -12_500_000, delta_credits: "12.5", created_at: "2026-12-30T12:00:00Z" });
  assert.equal(settle.amount, "−12.5");
  assert.equal(settle.group, "spend");

  const release = balanceEntryToRow({ kind: "release", delta_micro: 0, delta_credits: "0", created_at: "2026-12-30T12:00:00Z" });
  assert.equal(release.amount, "0");
  assert.equal(ledgerEntryMatchesChip(release, "spend"), false);
});

/* ─────────────── разбор ответа и клиент ─────────────── */

test("parseLedgerResponse: полный контракт и owner-режим", () => {
  const ownerRaw = {
    enabled: false,
    unlimited: true,
    entries: [
      {
        id: "4",
        kind: "topup",
        delta_micro: 1_000_000_000,
        delta_credits: "1000",
        memo: "крипта",
        project_id: null,
        project_title: null,
        step_code: null,
        ref_table: "crypto_invoices",
        created_at: "2026-12-10T10:00:00Z",
        balance_after_micro: 4_000_000_000,
        status: "topup",
      },
    ],
    total: 4,
    limit: 50,
    offset: 0,
    summary: {
      spent_micro: 0,
      spent_credits: "0",
      topup_micro: 4_000_000_000,
      topup_credits: "4000",
      promo_micro: 0,
      promo_credits: "0",
      released_micro: 0,
      released_credits: "0",
      balance_micro: 4_000_000_000,
      balance_credits: "4000",
      held_micro: 0,
      held_credits: "0",
    },
  };
  const parsed = parseLedgerResponse(ownerRaw) as LedgerResponse;
  assert.ok(parsed);
  assert.equal(parsed.enabled, false);
  assert.equal(parsed.unlimited, true);
  assert.equal(parsed.entries.length, 1);
  assert.equal(parsed.entries[0].delta_credits, "1000");
  assert.equal(parsed.total, 4);
  assert.equal(parsed.summary.topup_credits, "4000");
  assert.equal(parsed.summary.spent_credits, "0");
  assert.equal(ledgerMode(parsed), "owner");
});

test("parseLedgerResponse: не-ledger ответ → null, а не падение", () => {
  assert.equal(parseLedgerResponse(null), null);
  assert.equal(parseLedgerResponse("oops"), null);
  assert.equal(parseLedgerResponse({ ok: true }), null);
  assert.equal(parseLedgerResponse({ entries: "nope" }), null);
});

test("normalizeLedgerEntry: терпит отсутствие необязательных полей и чистит знак", () => {
  const e = normalizeLedgerEntry({ id: 5, kind: "settle", delta_micro: -5_210_000, delta_credits: "-5.21" }, 0);
  assert.ok(e);
  assert.equal(e.id, 5);
  assert.equal(e.delta_credits, "5.21");
  assert.equal(e.project_id, null);
  assert.equal(normalizeLedgerEntry({}, 0), null);
  assert.equal(normalizeLedgerEntry({ kind: "settle" }, 0)?.delta_credits, "0");
});

test("normalizeLedgerSummary: отсутствующие поля не роняют сводку, micro выводит кредиты", () => {
  const s = normalizeLedgerSummary({ spent_micro: 12_500_000, topup_credits: "300" });
  assert.equal(s.spent_micro, 12_500_000);
  assert.equal(s.spent_credits, "12.5");
  assert.equal(s.topup_credits, "300");
  assert.equal(s.topup_micro, 0);
  assert.equal(s.promo_credits, "0");
  assert.equal(normalizeLedgerSummary(undefined).spent_micro, 0);
});

test("ledgerMode: enabled=true и не unlimited — ledger; иначе owner/unknown", () => {
  assert.equal(ledgerMode({ enabled: true, unlimited: false }), "ledger");
  assert.equal(ledgerMode({ enabled: false, unlimited: true }), "owner");
  assert.equal(ledgerMode({ enabled: false, unlimited: false }), "owner");
  assert.equal(ledgerMode({ enabled: true, unlimited: true }), "owner");
  assert.equal(ledgerMode(null), "unknown");
});

test("buildLedgerUrl: параметры и CSV-kind, лишнее не отправляется", () => {
  assert.equal(buildLedgerUrl(), "/api/billing/ledger");
  assert.equal(
    buildLedgerUrl({ limit: 50, offset: 100, kind: "settle" }),
    "/api/billing/ledger?limit=50&offset=100&kind=settle",
  );
  assert.equal(
    buildLedgerUrl({ limit: 50, offset: 0, kind: ["refund", "release", "adjust"] }),
    "/api/billing/ledger?limit=50&kind=refund%2Crelease%2Cadjust",
  );
  assert.equal(
    buildLedgerUrl({ project_id: 7, from: "2026-12-01", to: "2026-12-30" }),
    "/api/billing/ledger?project_id=7&from=2026-12-01&to=2026-12-30",
  );
  // пустой kind-массив = без фильтра
  assert.equal(buildLedgerUrl({ kind: [] }), "/api/billing/ledger");
});

/* ─────────────── админская история ─────────────── */

test("админ-сумма: новый delta_micro приоритетнее старого amount, знак не теряется", () => {
  assert.deepEqual(adminLedgerAmount({ amount: -12, delta_micro: 0 }), { text: "−12", sign: -1 });
  assert.deepEqual(adminLedgerAmount({ amount: 12 }).text, "+12");
  const newSettle = adminLedgerAmount({ kind: "settle", delta_micro: -12_500_000, delta_credits: "12.50", amount: -12 });
  assert.deepEqual(newSettle, { text: "−12.50", sign: -1 });
  const newTopup = adminLedgerAmount({ kind: "topup", delta_micro: 1_000_000_000, delta_credits: "1000", amount: 1000 });
  assert.deepEqual(newTopup, { text: "+1000", sign: 1 });
  assert.deepEqual(adminLedgerAmount({ kind: "promo", amount: 0 }), { text: "0", sign: 0 });
});

test("баланс после: balance_after_micro приоритетнее, старый balance_after поддержан, иначе «—»", () => {
  assert.deepEqual(adminLedgerBalanceAfter({ balance_after_micro: 398_750_000, balance_after: 999 }), { text: "398,75", known: true });
  assert.deepEqual(adminLedgerBalanceAfter({ balance_after: 4000 }), { text: "4000", known: true });
  assert.deepEqual(adminLedgerBalanceAfter({ balance_after: 12.5 }), { text: "12,5", known: true });
  assert.deepEqual(adminLedgerBalanceAfter({}), { text: "—", known: false });
  assert.deepEqual(adminLedgerBalanceAfter({ balance_after: null }), { text: "—", known: false });
});

test("источник: крипта/купон/старт не подписываются «администратор»", () => {
  assert.equal(adminLedgerSource({ kind: "topup", admin: "администратор", ref_table: "crypto_invoices" }), "Крипто-пополнение");
  assert.equal(adminLedgerSource({ kind: "topup", admin: "администратор", memo: "Крипто-пополнение $10 (TRON)" }), "Крипто-пополнение");
  assert.equal(adminLedgerSource({ kind: "topup", admin: "администратор", memo: "Активация купона X" }), "Купон");
  assert.equal(adminLedgerSource({ kind: "topup", admin: "администратор", memo: "стартовый баланс при заведении учётки" }), "Стартовый баланс");
  assert.equal(adminLedgerSource({ kind: "topup", admin: "администратор", memo: "Подписка Pro" }), "Подписка");
  // произвольное ручное начисление без признаков — не «администратор» вслепую
  assert.equal(adminLedgerSource({ kind: "topup", admin: "администратор", memo: "бонус за отзыв" }), "Система / пополнение");
  assert.equal(adminLedgerSource({ kind: "topup", admin: "admin@studio" }), "admin@studio");
  assert.equal(adminLedgerSource({ kind: "settle", admin: "система", project_title: "Ролик", step_code: "n_img_pr" }), "Списание по факту");
  assert.equal(adminLedgerSource({ kind: "release" }), "Система");
});

test("проект/шаг админской проводки", () => {
  assert.equal(adminLedgerProject({ project_title: "Ролик", step_code: "n_img_pr" }), "Ролик · шаг n_img_pr");
  assert.equal(adminLedgerProject({ project_id: 7 }), "Проект 7");
  assert.equal(adminLedgerProject({}), "");
});

test("creditsFromMicro не врёт дробью у целых и не добавляет лишних нулей", () => {
  assert.equal(creditsFromMicro(1_000_000_000), "1000");
  assert.equal(creditsFromMicro(12_500_000), "12,5");
  assert.equal(creditsFromMicro(12_345_678), "12,35");
  assert.equal(creditsFromMicro(null), "0");
});

test("fetchLedger: 404 и чужой формат дают LedgerHttpError, успешный ответ — разобранный леджер", async () => {
  const original = globalThis.fetch;
  const setFetch = (fn: typeof fetch) => {
    (globalThis as unknown as { fetch: typeof fetch }).fetch = fn;
  };
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
  try {
    // ручки ещё нет (старый сервер) — UI должен уйти в fallback, а не упасть
    setFetch((async () => json({ detail: "Not Found" }, 404)) as typeof fetch);
    await assert.rejects(
      () => fetchLedger({ limit: 1 }),
      (err: unknown) => err instanceof LedgerHttpError && err.status === 404 && /Not Found/.test(err.message),
    );

    // ручка есть, но ответ не похож на леджер
    setFetch((async () => json({ ok: true })) as typeof fetch);
    await assert.rejects(
      () => fetchLedger({ limit: 1 }),
      (err: unknown) => err instanceof LedgerHttpError && err.status === 200 && /формат/.test(err.message),
    );

    // успешный ответ: URL с фильтром, записи и сводка разобраны
    setFetch((async (input: RequestInfo | URL) => {
      assert.equal(String(input), "/api/billing/ledger?limit=3&kind=settle");
      return json({
        enabled: true,
        unlimited: false,
        entries: [
          {
            id: "e1",
            kind: "settle",
            delta_micro: -12_500_000,
            delta_credits: "12.50",
            project_title: "Ролик",
            created_at: "2026-12-30T10:00:00Z",
          },
        ],
        total: 1,
        limit: 3,
        offset: 0,
        summary: { spent_micro: 12_500_000, spent_credits: "12.5" },
      });
    }) as typeof fetch);
    const resp = await fetchLedger({ limit: 3, kind: "settle" });
    assert.equal(resp.enabled, true);
    assert.equal(resp.entries.length, 1);
    assert.equal(resp.entries[0].kind, "settle");
    assert.equal(resp.entries[0].project_title, "Ролик");
    assert.equal(resp.summary.spent_credits, "12.5");
  } finally {
    setFetch(original);
  }
});
