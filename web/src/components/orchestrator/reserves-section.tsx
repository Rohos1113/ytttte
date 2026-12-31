"use client";
import {useCallback, useEffect, useState} from "react";
import {ApiError} from "@/lib/api";
import {listUnresolvedReserves, releaseReserve, type UnresolvedReserve} from "@/lib/action-layer";
import {useT} from "@/i18n/provider";
import {Button} from "@/components/ui/button";

function errorText(e: unknown): string {
  if (e instanceof ApiError && e.detail && typeof e.detail === "object") {
    const d = (e.detail as {detail?: {message?: string}}).detail ?? (e.detail as {message?: string});
    if (d && typeof d.message === "string") return d.message;
  }
  return "Сервер отклонил снятие резерва. Обновите список и повторите.";
}

export function ReservesSection() {
  const t = useT("orch-extra");
  const [items, setItems] = useState<UnresolvedReserve[] | null>(null);
  const [total, setTotal] = useState(0);
  const [reason, setReason] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState("");

  const money = (r: UnresolvedReserve): string =>
    typeof r.held_usd === "number"
      ? t("{usd} ({credits} кр.)", {usd: `$${r.held_usd.toFixed(2)}`, credits: r.held_credits})
      : t("{credits} кр.", {credits: r.held_credits});

  const load = useCallback(async () => {
    try {
      const r = await listUnresolvedReserves();
      setItems(r.items); setTotal(r.total_held_credits); setError("");
    } catch {
      setError("Список резервов недоступен.");
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      await load();
      if (!cancelled) timer = setTimeout(tick, 15000);
    };
    void tick();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [load]);

  if (!items || items.length === 0) {
    if (error) return <p role="alert" className="mt-3 text-xs text-amber-200">{t(error)}</p>;
    return note ? <p role="status" className="mt-3 text-xs text-emerald-200">{note}</p> : null;
  }

  async function release(r: UnresolvedReserve) {
    const key = `${r.plan_id}#${r.step_index}`;
    const why = (reason[key] ?? "").trim();
    if (why.length < 3) return;
    if (!window.confirm(t("Снять резерв {money} по шагу «{step}»? Вы сверили кабинет провайдера?", {money: money(r), step: r.title_ru ?? r.action_id}))) return;
    setBusy(key);
    try {
      const res = await releaseReserve(r.plan_id, r.step_index, why);
      setNote(t("Резерв снят: {n} кр.", {n: res.released_credits}));
      setError("");
      setReason((m) => ({...m, [key]: ""}));
      await load();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy("");
    }
  }

  return (
    <section data-testid="reserves-panel" className="mt-3 rounded border border-white/10 p-2 space-y-1.5 text-xs text-white/80">
      <h4>{t("Удерживаемые резервы слоя действий · {n} кр.", {n: total})}</h4>
      <p className="text-white/45">
        {t("Работа этих шагов шла в воркере, итог в учёт не попал, поэтому сумма удерживается в потолке. Проверьте списания в кабинете провайдера и только потом снимайте резерв (деньги это не возвращает).")}
      </p>
      <ul className="space-y-1.5">
        {items.map((r) => {
          const key = `${r.plan_id}#${r.step_index}`;
          return (
            <li key={key} className="rounded border border-white/10 p-1.5 space-y-1 break-words">
              <div>{t("{title} · шаг {index} · {money} · {status}", {title: r.title_ru ?? r.action_id, index: r.step_index + 1, money: money(r), status: r.status_ru ?? r.status})}</div>
              <div className="flex flex-wrap items-center gap-2">
                <input aria-label={t("Причина снятия резерва: {key}", {key})} value={reason[key] ?? ""} maxLength={500}
                  onChange={(e) => setReason((m) => ({...m, [key]: e.target.value}))}
                  placeholder={t("что проверили в кабинете (не короче 3 символов)")}
                  className="min-w-0 flex-1 basis-48 rounded border border-white/20 bg-transparent px-1.5 py-1 placeholder:text-white/30"/>
                <Button size="sm" variant="outline" data-testid={`release-${key}`}
                  disabled={busy !== "" || (reason[key] ?? "").trim().length < 3} onClick={() => void release(r)}>
                  {t("Снять резерв")}
                </Button>
              </div>
            </li>
          );
        })}
      </ul>
      {note && <p role="status" className="text-emerald-200">{note}</p>}
      {error && <p role="alert" className="text-amber-200">{t(error)}</p>}
    </section>
  );
}
