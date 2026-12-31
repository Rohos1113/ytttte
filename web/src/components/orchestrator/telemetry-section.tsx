"use client";
import {useEffect, useState} from "react";
import {useT} from "@/i18n/provider";
import {Button} from "@/components/ui/button";
import {observations, type TelemetrySummary} from "@/lib/observations";
import {INCIDENT_TYPE_RU} from "@/lib/diagnosis-view";

const WINDOWS: {label: string; hours: number | undefined}[] = [
  {label: "1 ч", hours: 1},
  {label: "24 ч", hours: 24},
  {label: "7 дней", hours: 168},
  {label: "всё время", hours: undefined},
];

type CostExtra = {
  by_provider?: Record<string, {calls: number; cost_usd: number; unknown_cost_calls: number}>;
  unknown_cost_calls?: number;
};

function CostNotes({cost}: {cost: TelemetrySummary["cost"] & CostExtra}) {
  const t = useT("orch-extra");
  const providers = Object.keys(cost.by_provider ?? {});
  const onlyVibecode = providers.length > 0 && providers.every((p) => p === "vibecode");
  const vibecode = cost.by_provider?.vibecode;
  return (
    <>
      {!onlyVibecode && (
        <p className="text-white/40">
          {t("Оценка по тарифам, откалиброванным по списанию кредитов Kie (кэш учтён); возможны отклонения для других форм запросов.")}
        </p>
      )}
      {vibecode && (
        <p className="text-white/40">
          {t("Vibecode: {cost} ({calls} запрос(ов)) — оценка по прайсу из снимка каталога (файл-снимок каталога, дата снимка неизвестна), не откалибрована по списанию. Фактический баланс в Vibecode может отличаться.", {
            cost: `$${vibecode.cost_usd.toFixed(4)}`,
            calls: vibecode.calls,
          })}
        </p>
      )}
      {(cost.unknown_cost_calls ?? 0) > 0 && (
        <p className="text-white/40">
          {t("У {n} запрос(ов) стоимость неизвестна: провайдер не вернул usage или модели нет в прайсе (в сумму они входят как $0).", {n: cost.unknown_cost_calls})}
        </p>
      )}
    </>
  );
}

export function TelemetrySection({projectId}: {projectId: number | null}) {
  const t = useT("orch-extra");
  const [summary, setSummary] = useState<TelemetrySummary | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [windowHours, setWindowHours] = useState<number | undefined>(24);

  const pct = (x: number | null): string => {
    return x == null ? t("неизвестно") : `${Math.round(x * 100)}%`;
  };

  useEffect(() => {
    setSummary(null);
    setError("");
    if (projectId == null) return;
    const controller = new AbortController();
    let cancelled = false;
    setBusy(true);

    void observations
      .telemetry(projectId, windowHours)
      .then((data) => {
        if (cancelled) return;
        setSummary(data);
        setError("");
      })
      .catch(() => {
        if (cancelled) return;
        setError("Телеметрия недоступна; сохранённые значения могут быть устаревшими.");
      })
      .finally(() => {
        if (!cancelled) setBusy(false);
      });

    void observations
      .telemetryStream(projectId, windowHours, (data) => {
        if (cancelled) return;
        setSummary(data);
        setError("");
        setBusy(false);
      }, controller.signal)
      .catch(() => {});

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [projectId, windowHours]);

  if (projectId == null) return null;

  return (
    <section data-testid="telemetry-panel" className="space-y-2 rounded border border-white/10 p-2 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <strong>{t("Телеметрия · проект #{id}", {id: projectId})}</strong>
        <div className="flex gap-1">
          {WINDOWS.map((w) => (
            <Button
              key={w.label}
              size="sm"
              variant={windowHours === w.hours ? "default" : "outline"}
              className="h-6 px-2 text-[11px]"
              disabled={busy}
              onClick={() => setWindowHours(w.hours)}
            >
              {t(w.label)}
            </Button>
          ))}
        </div>
        {busy && <span className="text-white/40">{t("обновление…")}</span>}
      </div>
      <p className="text-white/40">
        {t("Сводка по уже записанному журналу (наблюдение, диагностика, цикл решений, действия) за весь проект, а не по одному наблюдению. Ничего не изменяет и не запускает.")}
      </p>
      {error && (
        <p role="alert" className="text-amber-200">
          {t(error)}
        </p>
      )}
      {summary && (
        <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
          <div className="rounded border border-white/10 p-2">
            <strong>{t("Инциденты")}</strong>
            <p>
              {t("Всего: {total} · требуют внимания: {blocking} · подтверждённо исправлено: {resolved}", {
                total: summary.incidents.total,
                blocking: summary.incidents.blocking_open,
                resolved: summary.incidents.resolved_confirmed,
              })}
            </p>
            {Object.keys(summary.incidents.by_type).length > 0 && (
              <ul className="mt-1 space-y-0.5 text-white/60">
                {Object.entries(summary.incidents.by_type)
                  .sort((a, b) => b[1] - a[1])
                  .map(([type, count]) => (
                    <li key={type}>
                      {INCIDENT_TYPE_RU[type] ?? type}: {count}
                    </li>
                  ))}
              </ul>
            )}
          </div>
          <div className="rounded border border-white/10 p-2">
            <strong>{t("Цикл решений")}</strong>
            <p>
              {t("Завершённых циклов: {terminal} / {total} · доля случаев, переданных человеку: {rate}", {
                terminal: summary.decisions.terminal_count,
                total: summary.decisions.total,
                rate: pct(summary.decisions.human_review_rate),
              })}
            </p>
            <p>
              {t("Среднее число шагов модели: {avg} из максимум {max} (предохранитель от зацикливания)", {
                avg: summary.decisions.avg_model_steps?.toFixed(2) ?? t("неизвестно"),
                max: summary.decisions.max_model_steps ?? t("неизвестно"),
              })}
            </p>
          </div>
          <div className="rounded border border-white/10 p-2">
            <strong>{t("Задержка запросов к модели")}</strong>
            {Object.keys(summary.node_latency.by_node).length === 0 && (
              <p className="text-white/50">{t("Завершённых запросов к модели (начало и конец) не записано.")}</p>
            )}
            <ul className="space-y-0.5 text-white/60">
              {Object.entries(summary.node_latency.by_node).map(([node, stats]) => (
                <li key={node}>
                  {t("{node}: {count} запрос(ов), ~{avg} с ({min}–{max} с)", {
                    node,
                    count: stats.count,
                    avg: stats.avg_seconds.toFixed(1),
                    min: stats.min_seconds.toFixed(1),
                    max: stats.max_seconds.toFixed(1),
                  })}
                </li>
              ))}
            </ul>
            {summary.node_latency.unmatched_requests.length > 0 && (
              <p className="mt-1 text-amber-200">
                {t("Без завершения: {n} запрос(ов) — не скрыто, это операционно значимо.", {n: summary.node_latency.unmatched_requests.length})}
              </p>
            )}
          </div>
          <div className="rounded border border-white/10 p-2">
            <strong>{t("Лимит запросов по запускам")}</strong>
            {Object.keys(summary.budgets_by_execution).length === 0 && (
              <p className="text-white/50">{t("Управляемые запуски для этого проекта ещё не включались.")}</p>
            )}
            <ul className="space-y-0.5 text-white/60">
              {Object.entries(summary.budgets_by_execution).map(([execId, budget]) => (
                <li key={execId}>
                  {execId.slice(0, 8)}: {budget.requests_used}/{budget.request_limit} ({pct(budget.utilization)})
                  {budget.held ? <> · {t("на паузе")}</> : ""}
                </li>
              ))}
            </ul>
            <p className="mt-1 text-white/40">
              {t("Лимит запросов учитывает цикл решений, исполнителей и медиа; это не денежный потолок.")}
            </p>
          </div>
          <div className="rounded border border-white/10 p-2">
            <strong>{t("Стоимость запросов к языковым моделям")}</strong>
            {summary.cost.total_calls === 0 ? (
              <p className="text-white/50">
                {t("Пока не отслежено ни одного реального вызова (нет ключей доступа или ни один запрос ещё не ушёл).")}
              </p>
            ) : (
              <>
                <p>
                  {t("{cost} за {calls} запрос(ов)", {cost: `$${summary.cost.total_cost_usd.toFixed(4)}`, calls: summary.cost.total_calls})}
                  {summary.cost.failed_calls > 0 ? <> {t("({n} с ошибкой)", {n: summary.cost.failed_calls})}</> : ""}
                </p>
                <p className="text-white/60">
                  {t("Токены: {input} на входе / {output} на выходе", {input: summary.cost.total_prompt_tokens, output: summary.cost.total_completion_tokens})}
                  {summary.cost.total_cached_tokens > 0 ? <> / {t("{n} из кэша", {n: summary.cost.total_cached_tokens})}</> : ""}
                </p>
                <CostNotes cost={summary.cost} />
                <ul className="mt-1 space-y-0.5 text-white/60">
                  {Object.entries(summary.cost.by_model).map(([model, stats]) => (
                    <li key={model}>
                      {t("{model}: {cost} ({calls} запрос(ов))", {model, cost: `$${stats.cost_usd.toFixed(4)}`, calls: stats.calls})}
                    </li>
                  ))}
                </ul>
              </>
            )}
            <p className="mt-1 text-white/40">
              {t("Цена записана счётчиком расходов по тарифу на момент вызова; это не ценовое предложение провайдера.")}
            </p>
          </div>
        </div>
      )}
    </section>
  );
}
