"use client";
import { useState } from "react";
import { useFormat, useT } from "@/i18n/provider";
import { PanelShell, Section, Btn, Chips, StatusPill, Empty, card, ACCENT } from "./ui";

type Row = { d: string; a: number; m: "Карта" | "СБП" | "USDT"; s: "успешно" | "ожидает" | "ошибка" };
const HISTORY: Row[] = [
  { d: "12.10", a: 4200, m: "Карта", s: "ожидает" },
  { d: "28.09", a: 7800, m: "СБП", s: "успешно" },
  { d: "10.09", a: 3100, m: "USDT", s: "успешно" },
  { d: "02.09", a: 1500, m: "Карта", s: "ошибка" },
];
const METHODS = ["Карта", "СБП", "USDT"] as const;
type Method = (typeof METHODS)[number];
const FILTERS = ["Все", "успешно", "ожидает", "ошибка"] as const;
type Filter = (typeof FILTERS)[number];
const INCOME: { label: string; count: string; amount: number }[] = [
  { label: "Продажи нод в каталоге", count: "12 продаж", amount: 5400 },
  { label: "Продажи промтов", count: "31 продажа", amount: 3850 },
  { label: "Рефералы (10%)", count: "7 человек", amount: 1650 },
];
const STATS: { label: string; value: number; accent?: boolean }[] = [
  { label: "Доступно", value: 6350, accent: true },
  { label: "В холде", value: 4200 },
  { label: "Выплачено", value: 10900 },
];

/** "12.10" (день.месяц) → дата для форматирования по локали. */
function rowDate(d: string): Date {
  const [dd, mm] = d.split(".").map(Number);
  return new Date(2026, (mm || 1) - 1, dd || 1);
}

export function PayoutsPanel({ onClose }: { onClose: () => void }) {
  const t = useT("studio-extra");
  const fmt = useFormat();
  const [f, setF] = useState<Filter>("Все");
  const [method, setMethod] = useState<Method>("Карта");
  const rows = HISTORY.filter((r) => f === "Все" || r.s === f);
  return (
    <PanelShell title={t("Выплаты")} onClose={onClose}>
      <div className="grid grid-cols-3 gap-2">
        {STATS.map((s) => (
          <div key={s.label} className={card + " p-2.5"}><div className="text-sm text-zinc-500">{t(s.label)}</div><div className="mt-0.5 text-[16px] font-medium" style={{ color: s.accent ? ACCENT : "#fff" }}>{fmt.rub(s.value)}</div></div>
        ))}
      </div>
      <div className="flex items-center justify-between"><span className="text-sm text-zinc-500">{t("Минимум к выводу: {amount}", { amount: fmt.rub(1000) })}</span><Btn primary disabled title={t("скоро")}>{t("Запросить выплату")}</Btn></div>
      <Section title={t("Реквизиты")} right={<Chips value={t(method)} options={METHODS.map((m) => t(m))} onChange={(v) => setMethod(METHODS.find((m) => t(m) === v) ?? method)} />}>
        <div className={card + " flex items-center justify-between px-3 py-2.5"}>
          <span className="text-[14px] text-zinc-300">{method === "Карта" ? "•••• 8812" : method === "СБП" ? "+7 ••• ••• 41 07" : "TQ3x…9fA2"}</span>
          <span className="text-sm" style={{ color: ACCENT }}>{t("верифицировано")}</span>
        </div>
      </Section>
      <Section title={t("Источники дохода")}>
        <div className="space-y-1">
          {INCOME.map((it) => (
            <div key={it.label} className="flex items-center gap-2 rounded-[10px] px-2 py-2 hover:bg-white/[0.04]"><span className="flex-1 text-sm text-zinc-300">{t(it.label)}</span><span className="text-sm text-zinc-500">{t(it.count)}</span><span className="w-16 text-right text-sm text-white">{fmt.rub(it.amount)}</span></div>
          ))}
        </div>
      </Section>
      <Section title={t("История выплат")} right={<Chips value={t(f)} options={FILTERS.map((x) => t(x))} onChange={(v) => setF(FILTERS.find((x) => t(x) === v) ?? f)} />}>
        {rows.length === 0 ? <Empty text={t("Выплат ещё не было")} /> : (
          <div className="space-y-1">
            {rows.map((r, i) => (
              <div key={i} className="flex items-center gap-2 rounded-[10px] px-2 py-2 hover:bg-white/[0.04]">
                <span className="w-10 text-sm text-zinc-500">{fmt.date(rowDate(r.d), { day: "2-digit", month: "2-digit" })}</span><span className="flex-1 text-sm text-zinc-300">{t(r.m)}</span>
                <span className="text-sm text-white">{fmt.rub(r.a)}</span><StatusPill s={r.s} />
              </div>
            ))}
          </div>
        )}
      </Section>
    </PanelShell>
  );
}
