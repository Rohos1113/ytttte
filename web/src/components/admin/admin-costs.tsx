"use client";

/**
 * Вкладка «Расходы» админ-панели VIA: сводка по факту и списаниям, разрез по
 * дням, видам, моделям и проектам, прайс-лист с покрытием, сверка факт/списания
 * и кнопка «Пересчитать» (recount с dry_run и подтверждением).
 *
 * Контракт ручек — docs/cost-accounting.md, раздел «Контракт API v1».
 * Участнику ручки отдают 404: раздел не показываем и ошибок не сыплем.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Calculator, CircleDollarSign, Coins, Gauge, Scale } from "lucide-react";
import {
  adminApi,
  isNotFound,
  type AdminCostDay,
  type AdminCostRecount,
} from "@/lib/admin-api";
import { fetchLedger } from "@/lib/ledger";
import { useT } from "@/i18n/provider";
import {
  Badge,
  Btn,
  Card,
  Drawer,
  Empty,
  ErrorBox,
  MiniBars,
  Seg,
  Skel,
  Spinner,
  Stat,
  tableCls,
  tableWrap,
  tdCls,
  thCls,
  useAdminFormat,
  type AdminFormat,
} from "./admin-kit";
import { KIND_OPTIONS, costPeriod, shortDay } from "./admin-costs-format";
import { ModelsCard, PricesCard, ProjectsCard } from "./admin-costs-tables";

const DAY_OPTIONS = [
  { v: 7, t: "7 дн" },
  { v: 30, t: "30 дн" },
  { v: 90, t: "90 дн" },
];

/** Подписанная сумма: дельта может быть и в плюс, и в минус. */
const signedUsd = (n: number, af: AdminFormat): string =>
  `${n > 0 ? "+" : n < 0 ? "−" : ""}${af.usdCost(Math.abs(n))}`;

type DayPoint = {
  day: string;
  calls: number;
  actual_usd: number;
  credits_charged: number;
  unpriced_calls: number;
};

const aggregateDays = (rows: AdminCostDay[]): DayPoint[] => {
  const map = new Map<string, DayPoint>();
  for (const r of rows) {
    const point = map.get(r.day) ?? {
      day: r.day,
      calls: 0,
      actual_usd: 0,
      credits_charged: 0,
      unpriced_calls: 0,
    };
    point.calls += r.calls ?? 0;
    point.actual_usd += r.actual_usd ?? 0;
    point.credits_charged += r.credits_charged ?? 0;
    point.unpriced_calls += r.unpriced_calls ?? 0;
    map.set(r.day, point);
  }
  return [...map.values()].sort((a, b) => a.day.localeCompare(b.day));
};

export function AdminCostsTab() {
  const t = useT("admin");
  const af = useAdminFormat();
  const qc = useQueryClient();
  const [days, setDays] = useState(30);
  const [kind, setKind] = useState("");
  const [recountOpen, setRecountOpen] = useState(false);
  const period = useMemo(() => costPeriod(days), [days]);
  const kindParam = kind || undefined;

  const overview = useQuery({
    queryKey: ["admin", "costs", "overview", period.from, period.to],
    queryFn: () => adminApi.costsOverview(period),
    retry: false,
    staleTime: 30_000,
  });
  // Участнику ручки отдают 404 — раздел не показываем и красной ошибкой не шумим.
  const notFound = isNotFound(overview.error);
  const enabled = !notFound;

  const byDay = useQuery({
    queryKey: ["admin", "costs", "by-day", period.from, period.to, kind],
    queryFn: () => adminApi.costsByDay({ ...period, kind: kindParam }),
    enabled,
    retry: false,
  });

  const byModel = useQuery({
    queryKey: ["admin", "costs", "by-model", period.from, period.to, kind],
    queryFn: () => adminApi.costsByModel({ ...period, kind: kindParam }),
    enabled,
    retry: false,
  });

  const byProject = useQuery({
    queryKey: ["admin", "costs", "by-project", period.from, period.to],
    queryFn: () => adminApi.costsByProject(period),
    enabled,
    retry: false,
  });

  const prices = useQuery({
    queryKey: ["admin", "costs", "prices", kind],
    queryFn: () => adminApi.costsPrices({ kind: kindParam }),
    enabled,
    retry: false,
  });

  const reconcile = useQuery({
    queryKey: ["admin", "costs", "reconcile", period.from, period.to],
    queryFn: () => adminApi.costsReconcile(period),
    enabled,
    retry: false,
  });

  // Независимая проверка режима кассы по леджеру: owner-баннер не должен
  // зависеть только от новых полей сверки (переходный бэкенд). Ошибку/404
  // молча игнорируем — тогда решает ledger_enabled/mode из overview/reconcile.
  const ledgerProbe = useQuery({
    queryKey: ["admin", "costs", "ledger-mode"],
    queryFn: async () => {
      const resp = await fetchLedger({ limit: 1 });
      return resp.enabled && !resp.unlimited ? ("ledger" as const) : ("off" as const);
    },
    enabled,
    retry: false,
    staleTime: 60_000,
  });

  const refreshCosts = useCallback(() => {
    void qc.invalidateQueries({
      predicate: (q) => Array.isArray(q.queryKey) && q.queryKey[0] === "admin" && q.queryKey[1] === "costs",
    });
  }, [qc]);

  /* ── нет доступа: раздел не показываем, ошибку не шумим ── */
  if (notFound) {
    return (
      <Card title={t("Расходы")}>
        <Empty text={t("Раздел недоступен: подробности себестоимости видит только администратор студии.")} />
      </Card>
    );
  }

  const totals = overview.data?.totals;
  const byKind = overview.data?.by_kind ?? [];
  const series = aggregateDays(byDay.data ?? []);
  const seriesUsd = series.reduce((acc, p) => acc + p.actual_usd, 0);
  const seriesCalls = series.reduce((acc, p) => acc + p.calls, 0);
  const rec = reconcile.data;
  const refRows = rec?.by_ref_table ?? [];
  // Новый контракт сверки узнаём по cost-basis полям: в старом delta_usd был
  // charged − actual, в новом — charged/margin − actual. Без новых полей
  // (старый бэкенд) считаем по-старому и не выдаём старую дельту за cost-basis.
  const newReconcile =
    rec != null &&
    (rec.charged_cost_equivalent_usd != null ||
      rec.expected_charged_usd != null ||
      rec.margin != null ||
      rec.mode != null ||
      rec.ledger_enabled != null);
  const margin = rec?.margin ?? null;
  // Касса не ведётся: флаг из overview/reconcile, mode=owner, либо леджер сам
  // говорит enabled=false/unlimited=true (независимо от новых полей сверки).
  const ledgerOff =
    rec?.ledger_enabled === false ||
    overview.data?.ledger_enabled === false ||
    rec?.mode === "owner" ||
    overview.data?.mode === "owner" ||
    ledgerProbe.data === "off";
  const ledgerMode = rec?.mode ?? overview.data?.mode ?? null;
  const ledgerNote = rec?.note ?? overview.data?.note ?? null;
  const chargedCostEq = newReconcile
    ? (rec?.charged_cost_equivalent_usd ?? (margin && margin > 0 ? (rec?.charged_usd ?? 0) / margin : null))
    : null;
  const delta = rec ? (newReconcile ? rec.delta_usd : rec.charged_usd - rec.actual_usd) : null;
  const deltaTone =
    rec && !ledgerOff && delta != null ? (Math.abs(delta) < 0.01 ? ("ok" as const) : ("warn" as const)) : undefined;
  const ratio = rec && rec.actual_usd > 0 ? rec.charged_usd / rec.actual_usd : null;
  const ratioTone =
    rec && !ledgerOff && newReconcile && ratio != null && margin && margin > 0
      ? Math.abs(ratio - margin) <= 0.05 * margin
        ? ("ok" as const)
        : ("warn" as const)
      : undefined;
  const ratioHint = ledgerOff
    ? t("касса не ведётся — списаний нет")
    : newReconcile
      ? margin
        ? t("маржа ×{margin} — норма{ratio}", {
            margin: af.num(margin),
            ratio:
              rec?.ratio_to_margin != null
                ? ` (${t("ratio/маржа = {v}", {
                    v: af.number(rec.ratio_to_margin, {
                      minimumFractionDigits: 2,
                      maximumFractionDigits: 2,
                    }),
                  })})`
                : "",
          })
        : t("маржа в списаниях")
      : t("маржа в списаниях");
  // Реальные списания из леджера (linked + unlinked), если бэкенд их отдал:
  // это не тарифная оценка credits_charged, а сумма settle-проводок.
  const ledgerChargedUsd =
    totals && (totals.charged_linked_usd != null || totals.charged_unlinked_usd != null)
      ? (totals.charged_linked_usd ?? 0) + (totals.charged_unlinked_usd ?? 0)
      : null;
  const coverageTone =
    !totals || totals.calls === 0
      ? undefined
      : totals.price_coverage_pct >= 99
        ? "ok"
        : totals.price_coverage_pct >= 90
          ? "warn"
          : "bad";

  return (
    <div className="flex flex-col gap-3">
      {/* период, вид, пересчёт */}
      <div className="flex flex-wrap items-center gap-3">
        <span className="text-[13px] text-zinc-500">{t("Период")}</span>
        <div className="w-[240px]">
          <Seg value={days} options={DAY_OPTIONS.map((p) => ({ v: p.v, t: t(p.t) }))} onChange={setDays} />
        </div>
        <span
          className="text-[13px] text-zinc-500"
          title={t("Применяется к графику, моделям и прайсу; сводка и сверка — по всем видам")}
        >
          {t("Вид")}
        </span>
        <div className="w-[360px]">
          <Seg
            value={kind}
            options={KIND_OPTIONS.map((o) => ({ v: o.v, t: t(o.t) }))}
            onChange={setKind}
          />
        </div>
        <div className="flex-1" />
        {overview.data ? (
          <span className="text-[12px] text-zinc-600">
            {overview.data.from ?? period.from} — {overview.data.to ?? period.to}
          </span>
        ) : null}
        <Btn accent disabled={overview.isLoading} onClick={() => setRecountOpen(true)} title={t("Пересчитать себестоимость из прайсов")}>
          <Calculator className="h-4 w-4" />
          {t("Пересчитать")}
        </Btn>
      </div>

      {overview.isError ? <ErrorBox err={overview.error} retry={() => void overview.refetch()} /> : null}

      {overview.isLoading ? (
        <div className="flex flex-col gap-3">
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
            {Array.from({ length: 5 }).map((_, i) => (
              <Skel key={i} h={92} />
            ))}
          </div>
          <Skel h={220} />
          <Skel h={300} />
        </div>
      ) : totals ? (
        <>
          {ledgerOff ? (
            <div className="rounded-[12px] border border-amber-500/25 bg-amber-500/[0.07] px-4 py-3 text-[13px] leading-relaxed text-amber-100/90">
              <span className="font-medium">
                {t("Касса не ведётся{mode} — новые списания в леджере не проводятся.", {
                  mode: ledgerMode ? ` (${ledgerMode})` : "",
                })}
              </span>{" "}
              {t(
                "«Тарифная оценка списаний» и сверка ниже — расчёт по прайсу, а не фактические списания; фактические затраты провайдеров — в «Факте».",
              )}
              {ledgerNote ? <span className="mt-1 block text-[12px] text-amber-200/70">{ledgerNote}</span> : null}
            </div>
          ) : null}

          {/* сводка */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
            <Stat
              label={t("Факт (себестоимость)")}
              value={af.usdCost(totals.actual_usd)}
              hint={t("все виды за период")}
              tone={totals.actual_usd > 0 ? "ok" : undefined}
            />
            <Stat
              label={t("Тарифная оценка списаний, кр.")}
              value={af.credits(totals.credits_charged)}
              hint={t("{micro} мкр · оценка по прайсу, не леджер", { micro: af.micro(totals.credits_micro) })}
              extra={
                ledgerChargedUsd != null
                  ? t("фактически списано по леджеру: {usd}", { usd: af.usdCost(ledgerChargedUsd) })
                  : undefined
              }
            />
            <Stat
              label={t("Вызовов")}
              value={af.num(totals.calls)}
              hint={t("нерасценённых: {n}", { n: af.num(totals.unpriced_calls) })}
            />
            <Stat
              label={t("Покрытие прайса")}
              value={
                totals.calls > 0
                  ? `${af.number(totals.price_coverage_pct ?? 0, { minimumFractionDigits: 1, maximumFractionDigits: 1 })}%`
                  : "—"
              }
              hint={t("доля вызовов с ценой")}
              tone={coverageTone}
            />
            <Stat
              label={t("Нерасценено")}
              value={af.num(totals.unpriced_calls)}
              hint={t("цена неизвестна — в ноль не идёт")}
              extra={
                totals.legacy_zero_calls
                  ? t("из них старых с нулевой ценой: {n}", { n: af.num(totals.legacy_zero_calls) })
                  : undefined
              }
              tone={totals.unpriced_calls > 0 ? "bad" : undefined}
            />
          </div>

          {totals.unpriced_calls > 0 ? (
            <div className="rounded-[12px] border border-amber-500/20 bg-amber-500/[0.06] px-4 py-2.5 text-[13px] text-amber-200/90">
              {t(
                "У {n} вызовов нет цены в прайсе — в факте они не учтены (это не ноль). Покрытие закрывается строкой «Прайс-лист и покрытие» и кнопкой «Пересчитать».",
                { n: af.num(totals.unpriced_calls) },
              )}
            </div>
          ) : null}

          <div className="text-[12px] leading-relaxed text-zinc-600">
            {t(
              "«Кредиты (оценка)» в разбивках ниже — тарифный расчёт по прайсу (себестоимость × маржа), а не списания из леджера. Фактические списания по леджеру — в блоке «Сверка»; в owner-режиме касса не ведётся.",
            )}
          </div>

          {/* дни + виды */}
          <div className="grid gap-3 xl:grid-cols-[1.4fr_1fr]">
            <Card
              title={t("По дням{kind} · {days} дн", {
                kind: kind ? ` · ${af.kind(kind)}` : "",
                days: af.num(days),
              })}
              icon={<Gauge className="h-4 w-4" />}
              className="min-w-0"
              right={
                <span className="text-[12px] text-zinc-500">
                  {t("{usd} · {calls} выз.", { usd: af.usdCost(seriesUsd), calls: af.num(seriesCalls) })}
                  {byDay.isFetching && !byDay.isLoading ? <>{" · "}{t("обновляем…")}</> : null}
                </span>
              }
            >
              {byDay.isLoading ? (
                <Skel h={180} />
              ) : byDay.isError ? (
                <ErrorBox err={byDay.error} retry={() => void byDay.refetch()} />
              ) : series.length === 0 ? (
                <Empty text={t("За период расходов нет.")} />
              ) : (
                <>
                  <MiniBars
                    points={series.map((p) => ({
                      label: shortDay(p.day),
                      value: p.actual_usd,
                      hint: t("{day} · {calls} выз.", { day: p.day, calls: af.num(p.calls) }),
                    }))}
                    height={140}
                    format={af.usdCost}
                    accent="#fbbf24"
                  />
                  <div className="mt-3 max-h-[240px] overflow-y-auto">
                    <table className={tableCls}>
                      <thead>
                        <tr>
                          <th className={thCls}>{t("День")}</th>
                          <th className={thCls}>{t("Вызовы")}</th>
                          <th className={thCls}>{t("Факт")}</th>
                          <th className={thCls}>{t("Кредиты (оценка)")}</th>
                          <th className={thCls}>{t("Без цены")}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {series.map((p) => (
                          <tr key={p.day}>
                            <td className={tdCls}>
                              <span className="whitespace-nowrap text-zinc-400">{p.day}</span>
                            </td>
                            <td className={tdCls}>{af.num(p.calls)}</td>
                            <td className={tdCls}>
                              <span className="whitespace-nowrap font-mono text-[13px]">{af.usdCost(p.actual_usd)}</span>
                            </td>
                            <td className={tdCls}>
                              <span className="whitespace-nowrap">{af.credits(p.credits_charged)}</span>
                            </td>
                            <td className={tdCls}>
                              {p.unpriced_calls > 0 ? (
                                <span className="text-red-300/90">{af.num(p.unpriced_calls)}</span>
                              ) : (
                                <span className="text-zinc-600">0</span>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </Card>

            <Card title={t("По видам")} icon={<CircleDollarSign className="h-4 w-4" />} className="min-w-0">
              {byKind.length === 0 ? (
                <Empty text={t("За период расходов нет.")} />
              ) : (
                <div className={tableWrap}>
                  <table className={tableCls}>
                    <thead>
                      <tr>
                        <th className={thCls}>{t("Вид")}</th>
                        <th className={thCls}>{t("Вызовы")}</th>
                        <th className={thCls}>{t("Единицы")}</th>
                        <th className={thCls}>{t("Факт")}</th>
                        <th className={thCls}>{t("Кредиты (оценка)")}</th>
                        <th className={thCls}>{t("Без цены")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {byKind.map((k) => (
                        <tr key={k.kind}>
                          <td className={tdCls}>
                            <Badge tone={k.kind === "llm" ? "info" : k.kind === "video" ? "ok" : "neutral"}>
                              {af.kind(k.kind)}
                            </Badge>
                          </td>
                          <td className={tdCls}>{af.num(k.calls)}</td>
                          <td className={tdCls}>{k.units > 0 ? af.num(k.units) : "—"}</td>
                          <td className={tdCls}>
                            <span className="whitespace-nowrap font-mono text-[13px]">{af.usdCost(k.actual_usd)}</span>
                          </td>
                          <td className={tdCls}>
                            <span className="whitespace-nowrap">{af.credits(k.credits_charged)}</span>
                          </td>
                          <td className={tdCls}>
                            {k.unpriced_calls > 0 ? (
                              <span className="text-red-300/90">{af.num(k.unpriced_calls)}</span>
                            ) : (
                              <span className="text-zinc-600">0</span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>
          </div>

          {/* модели */}
          <ModelsCard
            rows={byModel.data ?? []}
            loading={byModel.isLoading}
            error={byModel.error}
            onRetry={() => void byModel.refetch()}
          />

          {/* проекты */}
          <ProjectsCard
            rows={byProject.data ?? []}
            loading={byProject.isLoading}
            error={byProject.error}
            onRetry={() => void byProject.refetch()}
          />

          {/* прайс-лист */}
          <PricesCard
            rows={prices.data ?? []}
            loading={prices.isLoading}
            error={prices.error}
            onRetry={() => void prices.refetch()}
          />

          {/* сверка */}
          <Card title={t("Сверка: факт против списаний")} icon={<Scale className="h-4 w-4" />}>
            {reconcile.isLoading ? (
              <Skel h={160} />
            ) : reconcile.isError ? (
              <ErrorBox err={reconcile.error} retry={() => void reconcile.refetch()} />
            ) : !rec ? (
              <Empty text={t("Нет данных для сверки.")} />
            ) : (
              <>
                <div className={newReconcile ? "grid grid-cols-2 gap-2 lg:grid-cols-5" : "grid grid-cols-2 gap-2 lg:grid-cols-4"}>
                  <Stat label={t("Факт")} value={af.usdCost(rec.actual_usd)} hint={t("себестоимость вызовов")} />
                  <Stat
                    label={t("Списано")}
                    value={af.usdCost(rec.charged_usd)}
                    hint={newReconcile ? t("кредиты × $0.01 (price-basis)") : "credit_entries.settle, $"}
                  />
                  {newReconcile ? (
                    <Stat
                      label={t("Списано в себестоимости")}
                      value={chargedCostEq != null ? af.usdCost(chargedCostEq) : "—"}
                      hint={t("charged / маржа — сравнимо с фактом")}
                    />
                  ) : null}
                  <Stat
                    label={t("Дельта")}
                    value={delta != null ? signedUsd(delta, af) : "—"}
                    hint={
                      ledgerOff
                        ? t("касса не ведётся — списаний нет")
                        : newReconcile
                          ? t("списано/маржа − факт; норма ≈ 0")
                          : t("списано − факт")
                    }
                    tone={deltaTone}
                  />
                  <Stat
                    label={t("Списано на $1 факта")}
                    value={
                      ledgerOff
                        ? "—"
                        : ratio !== null
                          ? `×${af.number(ratio, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
                          : "—"
                    }
                    hint={ratioHint}
                    tone={ratioTone}
                  />
                </div>

                <div className="mt-3">
                  {refRows.length === 0 ? (
                    <Empty text={t("Списаний за период нет.")} />
                  ) : (
                    <div className={tableWrap}>
                      <table className={tableCls}>
                        <thead>
                          <tr>
                            <th className={thCls}>{t("Источник списания")}</th>
                            <th className={thCls}>{t("Записей")}</th>
                            <th className={thCls}>{t("Списано")}</th>
                            {newReconcile ? <th className={thCls}>{t("В себестоимости")}</th> : null}
                            <th className={thCls}>{t("Факт")}</th>
                            <th className={thCls}>{t("Дельта")}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {refRows.map((row) => {
                            // Новый контракт: у строки свой delta_usd в cost-basis;
                            // старый: дельта = списано − факт (раньше тут был перевёрнутый знак).
                            const rowChargedCost =
                              row.charged_cost_equivalent_usd ??
                              (newReconcile && margin && margin > 0 ? row.charged_usd / margin : null);
                            const baseCharged = rowChargedCost ?? row.charged_usd;
                            const rowDelta = row.delta_usd ?? baseCharged - row.actual_usd;
                            return (
                              <tr key={row.ref_table}>
                                <td className={tdCls}>
                                  <span className="font-mono text-[13px] text-white">{row.ref_table || "—"}</span>
                                </td>
                                <td className={tdCls}>{af.num(row.entries)}</td>
                                <td className={tdCls}>
                                  <span className="whitespace-nowrap font-mono text-[13px]">
                                    {af.usdCost(row.charged_usd)}
                                  </span>
                                </td>
                                {newReconcile ? (
                                  <td className={tdCls}>
                                    <span className="whitespace-nowrap font-mono text-[13px]">
                                      {rowChargedCost != null ? af.usdCost(rowChargedCost) : "—"}
                                    </span>
                                  </td>
                                ) : null}
                                <td className={tdCls}>
                                  <span className="whitespace-nowrap font-mono text-[13px]">
                                    {af.usdCost(row.actual_usd)}
                                  </span>
                                </td>
                                <td className={tdCls}>
                                  <span
                                    className={
                                      "whitespace-nowrap font-mono text-[13px] " +
                                      (ledgerOff || Math.abs(rowDelta) < 0.01 ? "text-zinc-500" : "text-amber-300/90")
                                    }
                                  >
                                    {signedUsd(rowDelta, af)}
                                  </span>
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>

                <div className="mt-2 space-y-1 text-[12px] text-zinc-600">
                  {ledgerOff ? (
                    <div>
                      {t("Касса не ведётся — новые списания в леджере не проводятся.{tail}", {
                        tail:
                          rec.charged_usd > 0.000001
                            ? " " +
                              t("За период есть исторические проводки на {usd}; дельта считается по ним.", {
                                usd: af.usdCost(rec.charged_usd),
                              })
                            : " " +
                              t(
                                "Списаний за период нет, поэтому дельта равна −факту; это ожидаемо, а не ошибка списания.",
                              ),
                      })}
                    </div>
                  ) : newReconcile ? (
                    <>
                      <div>
                        {t(
                          "Дельта — в себестоимости: «Списано в себестоимости» − «Факт»; при полном списании ≈ 0. «Списано» — кредиты по $0.01 (price-basis), не себестоимость.{expected}",
                          {
                            expected:
                              rec.expected_charged_usd != null
                                ? " " +
                                  t("Ожидалось списать по тарифу (факт × маржа): {usd}.", {
                                    usd: af.usdCost(rec.expected_charged_usd),
                                  })
                                : "",
                          },
                        )}
                      </div>
                      {rec.charged_unlinked_usd != null && rec.charged_unlinked_usd > 0.0001 ? (
                        <div>
                          {t(
                            "Без привязки к факту (ref_ids): {unlinked} из {charged} списанного; ожидаемая себестоимость этих проводок — {expected}.",
                            {
                              unlinked: af.usdCost(rec.charged_unlinked_usd),
                              charged: af.usdCost(rec.charged_usd),
                              expected: af.usdCost(rec.expected_unlinked_usd ?? 0),
                            },
                          )}
                        </div>
                      ) : null}
                    </>
                  ) : (
                    <div>
                      {t(
                        "Списания — из леджера кредитов с маржой; расхождение объясняется округлением, маржой и вызовами без привязки к проекту.",
                      )}
                    </div>
                  )}
                </div>
              </>
            )}
          </Card>
        </>
      ) : null}

      <RecountDrawer
        open={recountOpen}
        from={period.from}
        to={period.to}
        onClose={() => setRecountOpen(false)}
        onApplied={refreshCosts}
      />
    </div>
  );
}

/* ───────────────────────── пересчёт: dry_run → запись ───────────────────────── */

function RecountDrawer({
  open,
  from,
  to,
  onClose,
  onApplied,
}: {
  open: boolean;
  from: string;
  to: string;
  onClose: () => void;
  onApplied: () => void;
}) {
  const t = useT("admin");
  const af = useAdminFormat();
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<AdminCostRecount | null>(null);
  const [applied, setApplied] = useState<AdminCostRecount | null>(null);
  const [error, setError] = useState<unknown>(null);

  const dryRun = useCallback(async () => {
    setBusy(true);
    setError(null);
    setPreview(null);
    setApplied(null);
    try {
      setPreview(await adminApi.costsRecount({ from, to, dry_run: true }));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }, [from, to]);

  useEffect(() => {
    if (!open) {
      setPreview(null);
      setApplied(null);
      setError(null);
      return;
    }
    if (isNotFound(error)) return; // раздел недоступен — не долбим ручку
    void dryRun();
    // dryRun меняется только вместе с периодом; повторный запуск на закрытие не нужен
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, from, to]);

  const apply = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const r = await adminApi.costsRecount({ from, to, dry_run: false });
      setApplied(r);
      toast.success(
        t("Пересчёт записан: {n} вызов(ов), +{usd}", {
          n: af.num(r.priced),
          usd: af.usdCost(r.added_usd),
        }),
      );
      onApplied();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  const close = () => {
    if (busy) return;
    onClose();
  };

  const nothingToWrite = preview !== null && preview.priced === 0 && (preview.added_usd ?? 0) <= 0;

  return (
    <Drawer
      open={open}
      width={520}
      title={t("Пересчёт расходов")}
      subtitle={`${from} — ${to}${applied ? ` · ${t("записано")}` : ` · ${t("предварительный расчёт")}`}`}
      onClose={close}
    >
      {busy && !preview && !applied ? (
        <div className="flex items-center gap-3 text-[14px] text-zinc-500">
          <Spinner className="h-4 w-4" />
          {applied ? t("Записываем…") : t("Считаем, что изменится…")}
        </div>
      ) : error ? (
        <ErrorBox err={error} retry={() => void dryRun()} />
      ) : applied ? (
        <>
          <RecountResult r={applied} />
          <div className="mt-4 flex gap-2">
            <Btn accent onClick={close}>
              {t("Готово")}
            </Btn>
          </div>
        </>
      ) : preview ? (
        <>
          <RecountResult r={preview} />
          <div className="mt-3 rounded-[10px] bg-black/25 px-3 py-2.5 text-[13px] leading-relaxed text-zinc-400">
            {t(
              "Пересчёт заполняет себестоимость у вызовов без цены по текущему прайсу. Уже оценённые вызовы не меняются, кредиты и леджер не трогаются.",
            )}
          </div>
          {nothingToWrite ? (
            <div className="mt-2 text-[13px] text-amber-300/90">
              {t("Новых цен не нашлось — записывать нечего.")}
            </div>
          ) : null}
          <div className="mt-4 flex flex-wrap gap-2">
            <Btn accent disabled={busy || nothingToWrite} onClick={() => void apply()}>
              {busy ? t("Записываем…") : t("Пересчитать и записать")}
            </Btn>
            <Btn disabled={busy} onClick={close}>
              {t("Отмена")}
            </Btn>
          </div>
        </>
      ) : (
        <div className="flex items-center gap-3 text-[14px] text-zinc-500">
          <Spinner className="h-4 w-4" />
          {t("Считаем…")}
        </div>
      )}
    </Drawer>
  );
}

function RecountResult({ r }: { r: AdminCostRecount }) {
  const t = useT("admin");
  const af = useAdminFormat();
  return (
    <div className="grid grid-cols-2 gap-2">
      <Stat label={t("Просмотрено")} value={af.num(r.scanned)} hint={t("вызовов в периоде")} />
      <Stat label={t("Получат цену")} value={af.num(r.priced)} tone={r.priced > 0 ? "ok" : undefined} />
      <Stat
        label={t("Останутся без цены")}
        value={af.num(r.still_unpriced)}
        tone={r.still_unpriced > 0 ? "warn" : undefined}
      />
      <Stat label={t("Добавится к факту")} value={af.usdCost(r.added_usd)} hint="USD" />
    </div>
  );
}
