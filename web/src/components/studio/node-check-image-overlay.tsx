"use client";

/**
 * Меню проверки поверх готовой картинки: слева сверху каждого изображения.
 *
 * Требования владельца: проверка живёт не в шапке ноды, а на самой картинке —
 * слева сверху. Меню раскрывается по клику, все данные внутри СВЁРНУТЫ: список
 * проблем, механики проверки (переключаются по одной), промт перегенерации и
 * правила проверки (промт агента) — отдельными раскрывающимися строками.
 */

import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ChevronDown,
  ChevronRight,
  History,
  Loader2,
  Pencil,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  ShieldQuestion,
  X,
} from "lucide-react";
import { toast } from "sonner";

import { MechanicsSettings } from "@/components/studio/check-mechanics-settings";
import { NodeCheckHistoryDialog } from "@/components/studio/node-sheet-check-panel";
import { BestVariantMode, MechanicScores, NodeCheckVariants, scoreLabel } from "@/components/studio/node-check-variants";
import { api } from "@/lib/api";
import type {
  NodeCheckMechanic,
  NodeCheckPromptResponse,
  NodeCheckResponse,
  NodeCheckScope,
  NodeCheckSettingsResponse,
  NodeCheckUnit,
} from "@/lib/types";
import { errorMessageFromUnknown } from "@/lib/error-message";
import { cn } from "@/lib/utils";
import { useFormat, useT } from "@/i18n/provider";

const PREFIX: Record<NodeCheckScope, string> = {
  locations: "loc",
  heroes: "hero",
  backgrounds: "bg",
  frames: "frame",
  items: "item",
};

type Section = "problems" | "mechanics" | "prompt" | "rules" | "scores" | "variants";

/** Код единицы из названия файла/картинки: f16-abc.png → f16, c03 → c03. */
export function unitCodeFromTitle(title: string | null | undefined): string | null {
  const raw = String(title || "").trim();
  if (!raw) return null;
  const file = raw.split(/[\\/]/).pop() || raw;
  const match = file.match(/^([a-z]{1,3}\d{1,3})(?:[-_. ]|$)/i) || file.match(/^([a-z]{1,3}\d{1,3})$/i);
  return match ? match[1].toLowerCase() : null;
}

/** Номер кадра для проверки «Картинок»: «#12», «кадр 12», frame_012.png → 12. */
export function frameNumberFromLabel(title: string | null | undefined): string | null {
  const raw = String(title || "").trim();
  if (!raw) return null;
  const file = raw.split(/[\\/]/).pop() || raw;
  const match = file.match(/(\d+)/);
  return match ? String(Number(match[1])) : null;
}

/** Строка-аккордеон: по клику раскрывает содержимое, по умолчанию всё закрыто. */
function SectionRow({
  label,
  badge,
  open,
  onToggle,
  children,
}: {
  label: string;
  badge?: string;
  open: boolean;
  onToggle: () => void;
  children: React.ReactNode;
}) {
  const Icon = open ? ChevronDown : ChevronRight;
  return (
    <div className="rounded border border-white/10 bg-white/[0.03]">
      <button
        type="button"
        className="flex w-full items-center gap-1 px-1.5 py-1 text-left text-[10px] text-white/80 hover:bg-white/5"
        aria-expanded={open}
        onMouseDown={(e) => e.stopPropagation()}
        onClick={(e) => {
          e.stopPropagation();
          onToggle();
        }}
      >
        <Icon className="h-3 w-3 shrink-0 text-white/45" />
        <span className="truncate">{label}</span>
        {badge ? <span className="ml-auto shrink-0 font-mono text-[9px] text-white/45">{badge}</span> : null}
      </button>
      {open ? <div className="border-t border-white/10 px-1.5 py-1.5">{children}</div> : null}
    </div>
  );
}

export function NodeCheckImageOverlay({
  projectId,
  scope,
  code,
  className,
}: {
  projectId: number | null | undefined;
  scope: NodeCheckScope;
  code: string | null | undefined;
  className?: string;
}) {
  const t = useT("studio");
  const fmt = useFormat();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [section, setSection] = useState<Section | null>(null);
  const [promptDraft, setPromptDraft] = useState<string | null>(null);
  const [rulesDraft, setRulesDraft] = useState<string | null>(null);
  const [rulesEditing, setRulesEditing] = useState(false);

  const enabled = Number.isFinite(projectId) && !!code;
  const checkQ = useQuery<NodeCheckResponse>({
    queryKey: ["node-check", projectId, scope],
    queryFn: () => api.getNodeCheck(projectId as number, scope),
    enabled,
    staleTime: 15_000,
    // Пока меню открыто — держим статус свежим: авто-проверка после
    // перегенерации приходит с бэкенда сама, без нажатий.
    refetchInterval: (query) =>
      query.state.data?.job?.status === "running" ? 3000 : open ? 5000 : false,
  });

  const unitKey = code ? `${PREFIX[scope]}:${code}` : null;
  const unit: NodeCheckUnit | null = useMemo(
    () => checkQ.data?.units?.find((u) => u.key === unitKey) ?? null,
    [checkQ.data, unitKey],
  );

  const settingsQ = useQuery<NodeCheckSettingsResponse>({
    queryKey: ["node-check-settings", projectId, scope],
    queryFn: () => api.getNodeCheckSettings(projectId as number, scope),
    enabled,
    staleTime: 30_000,
  });
  const autoCheck = settingsQ.data?.settings?.auto_check ?? false;
  const saveAuto = useMutation({
    mutationFn: (next: boolean) => api.saveNodeCheckSettings(projectId as number, scope, { auto_check: next }),
    onSuccess: (_data, next) => {
      toast.message(next ? t("Автопроверка включена: проверка пойдёт сразу после перегенерации") : t("Автопроверка выключена"));
      void queryClient.invalidateQueries({ queryKey: ["node-check-settings", projectId, scope] });
    },
    onError: (error) => toast.error(errorMessageFromUnknown(error)),
  });

  const mechanics: NodeCheckMechanic[] = useMemo(
    () => checkQ.data?.mechanics ?? [],
    [checkQ.data],
  );
  const mechanicsOn = mechanics.filter((item) => item.enabled).length;
  const rulesQ = useQuery<NodeCheckPromptResponse>({
    queryKey: ["node-check-prompt", projectId, scope],
    queryFn: () => api.getNodeCheckPrompt(projectId as number, scope),
    enabled: enabled && open && section === "rules",
    staleTime: 60_000,
  });
  const saveRules = useMutation({
    mutationFn: (text: string) => api.saveNodeCheckPrompt(projectId as number, scope, { text }),
    onSuccess: () => {
      toast.success(t("Правила проверки сохранены"));
      setRulesEditing(false);
      void queryClient.invalidateQueries({ queryKey: ["node-check-prompt", projectId, scope] });
    },
    onError: (error) => toast.error(errorMessageFromUnknown(error)),
  });

  const check = useMutation({
    mutationFn: async () => {
      if (!unitKey) throw new Error(t("нет кода карточки"));
      return api.runNodeCheck(projectId as number, scope, [unitKey], false);
    },
    onSuccess: () => {
      toast.message(t("Проверка запущена"));
      void queryClient.invalidateQueries({ queryKey: ["node-check", projectId, scope] });
    },
    onError: (error) => toast.error(errorMessageFromUnknown(error)),
  });

  const regen = useMutation({
    mutationFn: async () => {
      if (!unitKey) throw new Error(t("нет кода карточки"));
      const prompt = (promptDraft ?? unit?.regen_prompt ?? "").trim();
      if (!prompt) throw new Error(t("нет промта для перегенерации — сначала прогони проверку"));
      return api.applyNodeCheckRegen(projectId as number, scope, { unit_key: unitKey, regen_prompt: prompt });
    },
    onSuccess: () => {
      toast.success(t("Перегенерация запущена — проверка подхватит новую картинку"));
      setOpen(false);
      void queryClient.invalidateQueries({ queryKey: ["node-check", projectId, scope] });
      void queryClient.invalidateQueries({ queryKey: ["project", projectId] });
    },
    onError: (error) => toast.error(errorMessageFromUnknown(error)),
  });

  if (!enabled) return null;

  const problems = unit?.problems ?? [];
  const verdict = unit?.verdict ?? null;
  const busy = check.isPending || regen.isPending || checkQ.data?.job?.status === "running";
  const badge =
    verdict === "pass"
      ? { icon: ShieldCheck, text: t("ок"), cls: "border-emerald-400/50 bg-emerald-500/25 text-emerald-100" }
      : verdict === "fail"
        ? {
            icon: ShieldAlert,
            text: problems.length ? `${problems.length}` : t("брак"),
            cls: "border-rose-400/50 bg-rose-500/25 text-rose-100",
          }
        : { icon: ShieldQuestion, text: "—", cls: "border-white/30 bg-black/60 text-white/80" };
  const Icon = badge.icon;
  const rulesText = rulesDraft ?? rulesQ.data?.text ?? "";

  const toggleSection = (next: Section) => setSection((cur) => (cur === next ? null : next));

  return (
    <>
    <div className={cn("absolute left-1.5 top-1.5 z-20 flex flex-col", className)}>
      <div className="flex items-center">
        <button
          type="button"
          data-node-check-overlay={unitKey ?? undefined}
          title={
            verdict === "fail"
              ? t("Проверка: {n} проблем — открыть список и промт", { n: problems.length })
              : verdict === "pass"
                ? t("Проверка пройдена")
                : t("Ещё не проверялось — открыть проверку")
          }
          className={cn(
            "nodrag nopan flex h-6 items-center gap-1 rounded-md border px-1.5 text-[10px] font-medium leading-none shadow-md backdrop-blur-sm transition-colors hover:brightness-110",
            badge.cls,
          )}
          onClick={(e) => {
            e.stopPropagation();
            setOpen((value) => !value);
            if (!open) void checkQ.refetch();
          }}
        >
          <Icon className={cn("h-3.5 w-3.5", busy && "animate-spin")} />
          {unit?.score_percent != null ? scoreLabel(unit.score_percent) : badge.text}
          {unit?.needs_variant_approval ? ` · ${t("подтвердить")}` : ""}
        </button>
        <button
          type="button"
          data-node-check-auto
          title={
            autoCheck
              ? t("Автопроверка включена: проверка стартует сама после перегенерации")
              : t("Включить автопроверку: после перегенерации проверка стартует сама")
          }
          aria-pressed={autoCheck}
          disabled={saveAuto.isPending || settingsQ.isLoading}
          className={cn(
            "nodrag nopan ml-1 flex h-6 items-center rounded-md border px-1 text-[9px] font-semibold leading-none shadow-md backdrop-blur-sm transition-colors disabled:opacity-50",
            autoCheck
              ? "border-amber-400/60 bg-amber-500/30 text-amber-50"
              : "border-white/25 bg-black/60 text-white/55 hover:text-white/85",
          )}
          onClick={(e) => {
            e.stopPropagation();
            saveAuto.mutate(!autoCheck);
          }}
        >
          {saveAuto.isPending ? <Loader2 className="h-3 w-3 animate-spin" /> : "AUTO"}
        </button>
        <button
          type="button"
          data-node-check-history
          title={t("История картинки: все версии и выбор любой на замену")}
          aria-label={t("История картинки")}
          className="nodrag nopan ml-1 flex h-6 items-center justify-center rounded-md border border-white/25 bg-black/60 px-1.5 text-white/65 shadow-md backdrop-blur-sm transition-colors hover:bg-black/80 hover:text-white"
          onClick={(e) => {
            e.stopPropagation();
            setOpen(false);
            setHistoryOpen(true);
          }}
        >
          <History className="h-3.5 w-3.5" />
        </button>
      </div>

      {open ? (
        <div
          className="mt-1 max-h-[70vh] w-80 space-y-1 overflow-y-auto rounded-lg border border-white/15 bg-[#111114]/95 p-2 text-left shadow-xl backdrop-blur-md"
          onMouseDown={(e) => e.stopPropagation()}
          onClick={(e) => e.stopPropagation()}
        >
          <div className="mb-1 flex items-center justify-between gap-2">
            <span className="truncate font-mono text-[10px] text-white/60">{unitKey}</span>
            <div className="flex items-center gap-1">
              <button
                type="button"
                title={t("Проверить эту картинку сейчас")}
                className="flex h-6 items-center gap-1 rounded border border-white/15 px-1.5 text-[10px] text-white/75 hover:bg-white/10 disabled:opacity-50"
                disabled={check.isPending}
                onClick={() => check.mutate()}
              >
                {check.isPending ? <Loader2 className="h-3 w-3 animate-spin" /> : <ShieldCheck className="h-3 w-3" />}
                {t("Проверить")}
              </button>
              <button
                type="button"
                title={t("Перегенерировать эту картинку по промту")}
                className="flex h-6 items-center gap-1 rounded border border-emerald-400/40 bg-emerald-500/15 px-1.5 text-[10px] text-emerald-100 hover:bg-emerald-500/25 disabled:opacity-50"
                disabled={regen.isPending}
                onClick={() => regen.mutate()}
              >
                {regen.isPending ? <Loader2 className="h-3 w-3 animate-spin" /> : <RefreshCw className="h-3 w-3" />}
                {t("Перегенерировать")}
              </button>
              <button
                type="button"
                title={t("Закрыть")}
                className="flex h-6 w-6 items-center justify-center rounded border border-white/15 text-white/60 hover:text-white"
                onClick={() => setOpen(false)}
              >
                <X className="h-3 w-3" />
              </button>
            </div>
          </div>

          <label
            className="flex cursor-pointer items-center justify-between gap-2 rounded border border-white/10 bg-white/5 px-1.5 py-1 text-[10px] text-white/80"
            onMouseDown={(e) => e.stopPropagation()}
            onClick={(e) => e.stopPropagation()}
          >
            <span>{t("Автопроверка после генерации и перегенерации")}</span>
            <input
              type="checkbox"
              className="h-3.5 w-3.5 accent-emerald-400"
              checked={autoCheck}
              disabled={saveAuto.isPending || settingsQ.isLoading}
              onChange={(e) => saveAuto.mutate(e.target.checked)}
            />
          </label>

          <BestVariantMode projectId={projectId as number} scope={scope} />
          <SectionRow label={t("Общая оценка и механики")} badge={scoreLabel(unit?.score_percent)}
            open={section === "scores"} onToggle={() => toggleSection("scores")}>
            <MechanicScores scores={unit?.mechanic_scores} mechanics={mechanics} />
          </SectionRow>
          <SectionRow label={unit?.needs_variant_approval ? t("Варианты · нужно подтверждение") : t("Варианты всех перегенераций")}
            badge={String(unit?.variants?.length ?? 0)} open={section === "variants"} onToggle={() => toggleSection("variants")}>
            {unit ? <NodeCheckVariants projectId={projectId as number} scope={scope} unit={unit} mechanics={mechanics} disabled={busy} /> : null}
          </SectionRow>

          <SectionRow
            label={t("Проблемы")}
            badge={`${problems.length}`}
            open={section === "problems"}
            onToggle={() => toggleSection("problems")}
          >
            {problems.length ? (
              <ul className="max-h-32 space-y-1 overflow-auto pr-1 text-[10px] leading-snug text-rose-100/90">
                {problems.map((problem, index) => (
                  <li key={index} className="flex gap-1">
                    <span className="shrink-0 text-rose-300">•</span>
                    <span>{problem}</span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-[10px] text-white/55">
                {verdict === "pass" ? t("Проверка пройдена, проблем нет") : t("Проблем ещё нет — запусти проверку")}
              </p>
            )}
          </SectionRow>

          <SectionRow
            label={t("Механики проверки")}
            badge={`${mechanicsOn}/${mechanics.length}`}
            open={section === "mechanics"}
            onToggle={() => toggleSection("mechanics")}
          >
            <MechanicsSettings projectId={projectId as number} scope={scope} />
          </SectionRow>

          <SectionRow
            label={t("Промт перегенерации")}
            badge={unit?.regen_prompt ? t("есть") : t("нет")}
            open={section === "prompt"}
            onToggle={() => toggleSection("prompt")}
          >
            <textarea
              value={promptDraft ?? unit?.regen_prompt ?? ""}
              onChange={(event) => setPromptDraft(event.target.value)}
              placeholder={t("Промт для перегенерации (заполнится после проверки)")}
              className="nodrag nopan h-24 w-full resize-none rounded border border-white/15 bg-black/50 p-1.5 font-mono text-[10px] leading-snug text-white/85 outline-none placeholder:text-white/30 focus:border-white/35"
              onMouseDown={(e) => e.stopPropagation()}
            />
            <p className="mt-1 text-[9px] text-white/40">
              {t("Правится только проблемное, лимит 4900 символов. Кнопка «Перегенерировать» — сверху.")}
            </p>
          </SectionRow>

          <SectionRow
            label={t("Правила проверки")}
            badge={rulesEditing ? t("правка") : undefined}
            open={section === "rules"}
            onToggle={() => toggleSection("rules")}
          >
            {rulesQ.isLoading ? (
              <p className="flex items-center gap-1 text-[10px] text-white/50">
                <Loader2 className="h-3 w-3 animate-spin" /> {t("загружаю правила")}
              </p>
            ) : rulesQ.isError ? (
              <p className="text-[10px] text-rose-200/80">{errorMessageFromUnknown(rulesQ.error)}</p>
            ) : (
              <>
                <textarea
                  value={rulesText}
                  readOnly={!rulesEditing}
                  onChange={(event) => setRulesDraft(event.target.value)}
                  className={cn(
                    "nodrag nopan h-40 w-full resize-none rounded border bg-black/50 p-1.5 font-mono text-[9px] leading-snug outline-none",
                    rulesEditing
                      ? "border-amber-400/40 text-white/90 focus:border-amber-300/60"
                      : "border-white/10 text-white/60",
                  )}
                  onMouseDown={(e) => e.stopPropagation()}
                />
                <div className="mt-1 flex items-center justify-between gap-2">
                  <span className="text-[9px] text-white/40">{t("{n} симв.", { n: rulesText.length })}</span>
                  {rulesEditing ? (
                    <div className="flex gap-1">
                      <button
                        type="button"
                        className="flex h-6 items-center gap-1 rounded border border-emerald-400/40 bg-emerald-500/15 px-1.5 text-[10px] text-emerald-100 hover:bg-emerald-500/25 disabled:opacity-50"
                        disabled={saveRules.isPending}
                        onClick={() => saveRules.mutate(rulesText)}
                      >
                        {saveRules.isPending ? <Loader2 className="h-3 w-3 animate-spin" /> : null}
                        {t("Сохранить")}
                      </button>
                      <button
                        type="button"
                        className="flex h-6 items-center rounded border border-white/15 px-1.5 text-[10px] text-white/70 hover:bg-white/10"
                        onClick={() => {
                          setRulesEditing(false);
                          setRulesDraft(null);
                        }}
                      >
                        {t("Отмена")}
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      className="flex h-6 items-center gap-1 rounded border border-white/15 px-1.5 text-[10px] text-white/75 hover:bg-white/10"
                      onClick={() => {
                        setRulesDraft(rulesQ.data?.text ?? "");
                        setRulesEditing(true);
                      }}
                    >
                      <Pencil className="h-3 w-3" />
                      {t("Править правила")}
                    </button>
                  )}
                </div>
              </>
            )}
          </SectionRow>

          <div className="flex items-center justify-between gap-2 pt-0.5">
            <span className="text-[9px] text-white/40">
              {unit?.checked_at ? fmt.dateTime(unit.checked_at) : t("не проверялось")}
            </span>
          </div>
        </div>
      ) : null}
    </div>
    <NodeCheckHistoryDialog
      open={historyOpen}
      onOpenChange={setHistoryOpen}
      projectId={projectId as number}
      scope={scope}
      label={unit?.title ?? code ?? scope}
      units={checkQ.data?.units ?? []}
      onJumpToUnit={() => setHistoryOpen(false)}
      initialUnitKey={unitKey}
    />
    </>
  );
}
