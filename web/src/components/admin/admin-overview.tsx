"use client";

/**
 * Вкладка «Обзор» админ-панели VIA: сводные цифры, мини-графики за период,
 * топ пользователей и моделей, состояние источников данных.
 */
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  BarChart3,
  Coins,
  CreditCard,
  Database,
  Images,
  Users,
  UserX,
} from "lucide-react";
import { adminApi, type AdminOverview } from "@/lib/admin-api";
import { useT } from "@/i18n/provider";
import {
  Badge,
  Btn,
  Card,
  Empty,
  ErrorBox,
  MiniBars,
  Seg,
  Skel,
  Stat,
  tableCls,
  tableWrap,
  tdCls,
  thCls,
  useAdminFormat,
} from "./admin-kit";

const PERIODS: { v: number; t: string }[] = [
  { v: 7, t: "7 дней" },
  { v: 30, t: "30 дней" },
  { v: 90, t: "90 дней" },
];

const SOURCES: { key: keyof AdminOverview["sources"]; label: string }[] = [
  { key: "users_db", label: "База пользователей" },
  { key: "tracker_db", label: "API Tracker" },
  { key: "state_db", label: "Снапшоты студии" },
  { key: "cloud", label: "Облако (CDN)" },
];

export function AdminOverviewTab() {
  const t = useT("admin");
  const af = useAdminFormat();
  const [days, setDays] = useState(30);
  const q = useQuery({
    queryKey: ["admin", "overview", days],
    queryFn: () => adminApi.overview(days),
  });
  const o = q.data;
  const shortDate = (s: string) =>
    s.length >= 10
      ? af.date(s, { timeZone: "Europe/Moscow", day: "2-digit", month: "2-digit" })
      : s;

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-3">
        <span className="text-[13px] text-zinc-500">{t("Период")}</span>
        <div className="w-[300px]">
          <Seg
            value={days}
            options={PERIODS.map((p) => ({ v: p.v, t: t(p.t) }))}
            onChange={setDays}
          />
        </div>
        <div className="flex-1" />
        {o ? (
          <span className="text-[12px] text-zinc-600">
            {t("обновлено {date}", { date: af.dateTime(o.generated_at) })}
          </span>
        ) : null}
      </div>

      {q.isError ? <ErrorBox err={q.error} retry={() => void q.refetch()} /> : null}

      {q.isLoading ? (
        <div className="flex flex-col gap-3">
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            {[0, 1, 2, 3, 4, 5, 6, 7].map((i) => (
              <Skel key={i} h={92} />
            ))}
          </div>
          <div className="grid gap-3 lg:grid-cols-2">
            {[0, 1, 2, 3].map((i) => (
              <Skel key={i} h={190} />
            ))}
          </div>
          <Skel h={240} />
        </div>
      ) : !o ? (
        <Empty text={t("Нет данных обзора")} action={<Btn onClick={() => void q.refetch()}>{t("Обновить")}</Btn>} />
      ) : (
        <>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Stat
              label={t("Пользователи")}
              value={af.num(o.users.total)}
              hint={t("+{n} новых за {days} дн", {
                n: af.num(o.users.new_period),
                days: af.num(o.period_days),
              })}
            />
            <Stat
              label={t("Активных за 7 дней")}
              value={af.num(o.users.active_7d)}
              hint={t("админов: {admins} · блокировано: {blocked}", {
                admins: af.num(o.users.admins),
                blocked: af.num(o.users.blocked),
              })}
              tone="ok"
            />
            <Stat
              label={t("Проекты")}
              value={af.num(o.projects.total)}
              hint={t("{active} в работе · {done} готово", {
                active: af.num(o.projects.active),
                done: af.num(o.projects.done),
              })}
            />
            <Stat
              label={t("Генераций за период")}
              value={af.num(o.generations.period)}
              hint={t("всего {total} · финалов {finals}", {
                total: af.num(o.generations.total),
                finals: af.num(o.generations.finals),
              })}
            />
            <Stat
              label={t("Запросов за период")}
              value={af.num(o.requests.period_calls)}
              hint={o.sources.tracker_db ? t("всего {total}", { total: af.num(o.requests.total) }) : t("API Tracker недоступен")}
              tone={o.sources.tracker_db ? undefined : "warn"}
            />
            <Stat
              label={t("Расход за период")}
              value={af.usd(o.requests.period_cost_usd)}
              hint={t("ошибок: {n}", { n: af.num(o.requests.period_errors) })}
              tone={o.requests.period_errors > 0 ? "warn" : undefined}
            />
            <Stat
              label={t("Баланс кредитов у клиентов")}
              value={af.num(o.credits.balance_total)}
              hint={t("выдано {issued} · списано {spent}", {
                issued: af.num(o.credits.issued),
                spent: af.num(o.credits.spent),
              })}
            />
            <Stat
              label={t("Доход по подпискам (MRR)")}
              value={af.rub(o.subscriptions.mrr_monthly_rub)}
              hint={t("в месяц · {active} активных · {expiring} истекают", {
                active: af.num(o.subscriptions.active),
                expiring: af.num(o.subscriptions.expiring_7d),
              })}
              extra={
                o.subscriptions.mrr_rub > o.subscriptions.mrr_monthly_rub
                  ? t("Сумма по активным подпискам: {rub}", { rub: af.rub(o.subscriptions.mrr_rub) })
                  : undefined
              }
            />
          </div>

          <div className="grid gap-3 lg:grid-cols-2">
            <Card title={t("Генерации · {days} дн", { days: af.num(days) })} icon={<Images className="h-4 w-4" />}>
              {o.series.some((p) => p.generations > 0) ? (
                <MiniBars
                  points={o.series.map((p) => ({
                    label: shortDate(p.date),
                    value: p.generations,
                    hint: p.date,
                  }))}
                  height={120}
                  format={af.num}
                />
              ) : (
                <Empty text={t("Нет генераций за период")} />
              )}
            </Card>

            <Card title={t("Запросы · {days} дн", { days: af.num(days) })} icon={<Activity className="h-4 w-4" />}>
              {o.sources.tracker_db ? (
                o.series.some((p) => p.requests > 0) ? (
                  <MiniBars
                    points={o.series.map((p) => ({
                      label: shortDate(p.date),
                      value: p.requests,
                      hint: p.date,
                    }))}
                    height={120}
                    format={af.num}
                    accent="#38bdf8"
                  />
                ) : (
                  <Empty text={t("Нет запросов за период")} />
                )
              ) : (
                <Empty text={t("API Tracker недоступен — статистика запросов не собирается")} />
              )}
            </Card>

            <Card title={t("Расход · {days} дн", { days: af.num(days) })} icon={<CreditCard className="h-4 w-4" />}>
              {o.series.some((p) => p.cost_usd > 0) ? (
                <MiniBars
                  points={o.series.map((p) => ({
                    label: shortDate(p.date),
                    value: p.cost_usd,
                    hint: p.date,
                  }))}
                  height={120}
                  format={(n) => af.usd(n)}
                  accent="#fbbf24"
                />
              ) : (
                <Empty text={t("Нет расходов за период")} />
              )}
            </Card>

            <Card title={t("Списания кредитов · {days} дн", { days: af.num(days) })} icon={<Coins className="h-4 w-4" />}>
              {o.series.some((p) => p.credits_spent > 0) ? (
                <MiniBars
                  points={o.series.map((p) => ({
                    label: shortDate(p.date),
                    value: p.credits_spent,
                    hint: p.date,
                  }))}
                  height={120}
                  format={af.num}
                  accent="#a78bfa"
                />
              ) : (
                <Empty text={t("Нет списаний за период")} />
              )}
            </Card>
          </div>

          <div className="grid gap-3 xl:grid-cols-2">
            <Card
              title={t("Топ пользователей")}
              icon={<Users className="h-4 w-4" />}
              right={<span className="text-[12px] text-zinc-500">{t("{n} в списке", { n: af.num(o.top_users.length) })}</span>}
            >
              {o.top_users.length ? (
                <div className={tableWrap}>
                  <table className={tableCls}>
                    <thead>
                      <tr>
                        <th className={thCls}>{t("Пользователь")}</th>
                        <th className={thCls}>{t("Генерации")}</th>
                        <th className={thCls}>{t("Запросы")}</th>
                        <th className={thCls}>{t("Расход")}</th>
                        <th className={thCls}>{t("Баланс")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {o.top_users.map((u) => (
                        <tr key={u.user_id}>
                          <td className={tdCls}>
                            <div className="text-white">{u.name || u.username || `#${u.user_id}`}</div>
                            <div className="text-[12px] text-zinc-500">@{u.username || "—"}</div>
                          </td>
                          <td className={tdCls}>{af.num(u.generations)}</td>
                          <td className={tdCls}>{af.num(u.requests)}</td>
                          <td className={tdCls}>{af.usd(u.cost_usd)}</td>
                          <td className={tdCls + (u.balance_credits < 0 ? " text-red-400" : "")}>
                            {af.num(u.balance_credits)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <Empty text={t("Пока нет активности пользователей")} />
              )}
            </Card>

            <Card
              title={t("Топ моделей")}
              icon={<BarChart3 className="h-4 w-4" />}
              right={<span className="text-[12px] text-zinc-500">{t("{n} в списке", { n: af.num(o.models.length) })}</span>}
            >
              {o.models.length ? (
                <div className={tableWrap}>
                  <table className={tableCls}>
                    <thead>
                      <tr>
                        <th className={thCls}>{t("Провайдер")}</th>
                        <th className={thCls}>{t("Модель")}</th>
                        <th className={thCls}>{t("Вызовы")}</th>
                        <th className={thCls}>{t("Расход")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {o.models.map((m) => (
                        <tr key={`${m.provider}-${m.model}`}>
                          <td className={tdCls}>{m.provider || "—"}</td>
                          <td className={tdCls}>
                            <span className="font-mono text-[13px] text-white">{m.model}</span>
                          </td>
                          <td className={tdCls}>{af.num(m.calls)}</td>
                          <td className={tdCls}>{af.usd(m.cost_usd)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <Empty text={t("Нет вызовов моделей за период")} />
              )}
            </Card>
          </div>

          <div className="grid gap-3 xl:grid-cols-2">
            <Card
              title={t("Без владельца")}
              icon={<UserX className="h-4 w-4" />}
              right={<span className="text-[12px] text-zinc-500">{t("не привязано к аккаунтам")}</span>}
            >
              <div className="grid grid-cols-2 gap-2">
                <Stat label={t("Проекты")} value={af.num(o.unattributed.projects)} />
                <Stat label={t("Генерации")} value={af.num(o.unattributed.generations)} />
                <Stat label={t("Запросы")} value={af.num(o.unattributed.requests)} />
                <Stat label={t("Расход")} value={af.usd(o.unattributed.cost_usd)} />
              </div>
              <div className="mt-2 text-[12px] text-zinc-600">
                {t("Старые проекты и запросы без owner_id — их расходы не попадают в карточки пользователей.")}
              </div>
            </Card>

            <Card title={t("Источники данных")} icon={<Database className="h-4 w-4" />}>
              <div className="flex flex-wrap gap-2">
                {SOURCES.map((s) => {
                  const ok = o.sources[s.key];
                  return (
                    <div key={s.key} className="flex items-center gap-2 rounded-[10px] bg-black/25 px-3 py-2">
                      <span className="text-[13px] text-zinc-300">{t(s.label)}</span>
                      <Badge tone={ok ? "ok" : "neutral"}>{ok ? t("доступно") : t("нет данных")}</Badge>
                    </div>
                  );
                })}
              </div>
              {!o.sources.tracker_db ? (
                <div className="mt-2 text-[12px] text-amber-400/90">
                  {t(
                    "API Tracker не отвечает — данные запросов, расходов и моделей могут быть неполными. Проверь путь к tracker-базе во вкладке «Настройки».",
                  )}
                </div>
              ) : null}
              {!o.sources.cloud ? (
                <div className="mt-2 text-[12px] text-amber-400/90">
                  {t("Облачная синхронизация не подключена — расходы с других ПК не видны.")}
                </div>
              ) : null}
            </Card>
          </div>
        </>
      )}
    </div>
  );
}
