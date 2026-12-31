"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { errorMessageFromUnknown } from "@/lib/error-message";
import type { NodeCheckMechanic, NodeCheckMechanicScore, NodeCheckScope, NodeCheckUnit } from "@/lib/types";
import { cn } from "@/lib/utils";
import { useT } from "@/i18n/provider";

export function scoreLabel(score: number | null | undefined): string {
  return score != null && Number.isFinite(score) ? `${Math.round(Math.max(0, Math.min(100, score)))}/100` : "—/100";
}

export function MechanicScores({ scores, mechanics = [] }: {
  scores?: NodeCheckMechanicScore[]; mechanics?: NodeCheckMechanic[];
}) {
  const t = useT("studio");
  if (!scores?.length) return <p className="text-[10px] text-muted-foreground">{t("Оценки механик появятся после проверки.")}</p>;
  return <ul className="space-y-1 text-[10px]">
    {scores.map((score) => {
      const mechanic = mechanics.find((item) => item.id === score.id);
      const below = mechanic?.enabled !== false && score.score < (mechanic?.threshold ?? 80);
      return <li key={score.id} className="rounded border border-white/10 px-1.5 py-1">
        <div className="flex items-start justify-between gap-2">
          <span>{mechanic?.title ?? score.id}</span>
          <span className={cn("shrink-0 font-mono", below ? "text-amber-300" : "text-emerald-300")}>{scoreLabel(score.score)}</span>
        </div>
        <p className="mt-0.5 whitespace-pre-wrap break-words text-white/65">{score.reason || t("Причина не указана")}</p>
      </li>;
    })}
  </ul>;
}

export function BestVariantMode({ projectId, scope }: { projectId: number; scope: NodeCheckScope }) {
  const t = useT("studio");
  const client = useQueryClient();
  const settingsQ = useQuery({ queryKey: ["node-check-settings", projectId, scope], queryFn: () => api.getNodeCheckSettings(projectId, scope) });
  const save = useMutation({
    mutationFn: (mode: "auto" | "confirm") => api.saveNodeCheckSettings(projectId, scope, { best_variant_mode: mode }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["node-check-settings", projectId, scope] });
      void client.invalidateQueries({ queryKey: ["node-check", projectId, scope] });
    },
    onError: (error) => toast.error(errorMessageFromUnknown(error)),
  });
  return <label className="flex flex-col gap-1 rounded border border-white/10 p-1.5 text-[10px]">
    <span>{t("При достижении лимита циклов")}</span>
    <select aria-label={t("Выбор лучшего варианта при лимите")} value={settingsQ.data?.settings.best_variant_mode ?? "confirm"}
      disabled={save.isPending || settingsQ.isLoading || settingsQ.isError}
      onChange={(event) => save.mutate(event.target.value as "auto" | "confirm")}
      className="h-7 w-full rounded border border-white/15 bg-black/80 px-1 text-white">
      <option value="confirm">{t("Подтвердить вариант вручную")}</option>
      <option value="auto">{t("Автоматически выбрать лучший")}</option>
    </select>
    {settingsQ.isError ? <span className="text-red-300">{errorMessageFromUnknown(settingsQ.error)}</span> : null}
  </label>;
}

export function NodeCheckVariants({ projectId, scope, unit, mechanics = [], disabled = false }: {
  projectId: number; scope: NodeCheckScope; unit: NodeCheckUnit; mechanics?: NodeCheckMechanic[]; disabled?: boolean;
}) {
  const t = useT("studio");
  const client = useQueryClient();
  const select = useMutation({
    mutationFn: ({ id, approve }: { id: string; approve: boolean }) => api.selectNodeCheckVariant(projectId, scope, { unit_key: unit.key, variant_id: id, approve }),
    onSuccess: (_data, variables) => {
      toast.success(variables.approve ? t("Вариант подтверждён") : t("Вариант выбран"));
      for (const key of [["node-check", projectId, scope], ["node-check-history", projectId, scope], ["project", projectId]]) {
        void client.invalidateQueries({ queryKey: key });
      }
    },
    onError: (error) => toast.error(errorMessageFromUnknown(error)),
  });
  const variants = unit.variants ?? [];
  const best = variants.find((variant) => variant.id === unit.best_variant_id || variant.best);
  const busy = disabled || select.isPending;
  return <div className="space-y-1.5">
    {unit.needs_variant_approval ? <p className="rounded border border-amber-400/40 bg-amber-500/10 p-1.5 text-[10px] text-amber-200">{t("Достигнут лимит циклов. Просмотрите варианты и подтвердите подходящий.")}</p> : null}
    {best ? <button type="button" disabled={busy} onClick={() => select.mutate({ id: best.id, approve: true })}
      className="rounded border border-emerald-400/40 px-2 py-1 text-[10px] text-emerald-200 disabled:opacity-50">{t("Подтвердить лучший")}{" · "}{scoreLabel(best.score_percent)}</button> : null}
    {!variants.length ? <p className="text-[10px] text-muted-foreground">{t("Варианты появятся после проверки и перегенераций.")}</p> : null}
    <div className="grid grid-cols-2 gap-1.5">
      {variants.map((variant, index) => {
        const selected = variant.id === unit.selected_variant_id || variant.selected;
        const isBest = variant.id === unit.best_variant_id || variant.best;
        const recommended = variant.id === unit.recommended_variant_id;
        return <div key={variant.id} className={cn("min-w-0 rounded border p-1 text-[10px]", selected ? "border-emerald-400/60" : "border-white/15")}>
          {variant.image_url ? <a href={variant.image_url} target="_blank" rel="noreferrer" title={t("Открыть вариант крупно")}>
            <img src={variant.image_url} alt={t("Вариант {n}, цикл {cycle}", { n: index + 1, cycle: variant.cycle ?? 0 })} loading="lazy" className="h-24 w-full rounded bg-black/40 object-contain" />
          </a> : <p className="flex h-24 items-center justify-center text-white/40">{t("Нет превью")}</p>}
          <p className="mt-1">{t("Цикл")} {variant.cycle ?? 0} · {scoreLabel(variant.score_percent)} · {variant.verdict ?? t("не проверено")}</p>
          <p className="text-emerald-200">{selected ? t("Активный") : null}{selected && isBest ? " " : null}{isBest ? t("Лучший") : null}</p>
          {recommended && unit.needs_variant_approval ? <p className="text-amber-200">{t("К подтверждению")}</p> : null}
          <details className="my-1"><summary className="cursor-pointer text-white/60">{t("Оценки и причины")}</summary><MechanicScores scores={variant.mechanic_scores} mechanics={mechanics} /></details>
          <div className="flex flex-wrap gap-1">
            <button type="button" disabled={busy || selected} onClick={() => select.mutate({ id: variant.id, approve: false })} className="rounded border border-white/20 px-1.5 py-1 disabled:opacity-50">{t("Выбрать")}</button>
            <button type="button" disabled={busy} onClick={() => select.mutate({ id: variant.id, approve: true })} className="rounded border border-emerald-400/40 px-1.5 py-1 text-emerald-200 disabled:opacity-50">{t("Подтвердить")}</button>
          </div>
        </div>;
      })}
    </div>
  </div>;
}
