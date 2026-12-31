"use client";

import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Clapperboard, Film, Layers, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { errorMessageFromUnknown } from "@/lib/error-message";
import { api } from "@/lib/api";
import { projectDisplayName } from "@/lib/project-display";
import type { PipelineMode, ProjectSummary } from "@/lib/types";
import { groupMatchesPipelineMode, usePipelineMode } from "@/hooks/use-pipeline-mode";
import { useT } from "@/i18n/provider";
import { GroupModeBadge } from "@/components/canvas/node-palette";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { cn } from "@/lib/utils";

/**
 * Компактное меню создания проекта: название, механика (v1/v2) и стартовая
 * группа нод, совместимая с выбранной механикой (или «без группы»).
 * Проект создаётся сразу с выбранной группой (start_group_id), режим
 * синхронизируется с воркспейсом.
 */
export function NewProjectWizard({
  trigger,
  onCreated,
  folderId = null,
  open: openProp,
  onOpenChange,
}: {
  trigger?: React.ReactNode;
  onCreated: (p: ProjectSummary) => void;
  folderId?: string | null;
  /** Внешнее управление: нужно, когда окно открывают не кнопкой «+», а событием. */
  open?: boolean;
  onOpenChange?: (v: boolean) => void;
}) {
  const [innerOpen, setInnerOpen] = useState(false);
  const open = openProp ?? innerOpen;
  const setOpen = onOpenChange ?? setInnerOpen;
  const t = useT("sidebar");
  const [workspaceMode, setWorkspaceMode] = usePipelineMode();
  const [projectTitle, setProjectTitle] = useState("");
  const [pipelineMode, setPipelineMode] = useState<PipelineMode>(workspaceMode);
  /** "" — «без группы»; иначе id совместимой группы. */
  const [startGroupId, setStartGroupId] = useState("");
  const qc = useQueryClient();

  // При открытии — текущая механика воркспейса и «без группы» по умолчанию.
  useEffect(() => {
    if (!open) return;
    setPipelineMode(workspaceMode);
    setStartGroupId("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const groupsQuery = useQuery({
    queryKey: ["node-groups", pipelineMode],
    queryFn: () => api.listNodeGroups(pipelineMode),
    enabled: open,
    staleTime: 30_000,
  });
  const groups = useMemo(
    () =>
      (groupsQuery.data ?? []).filter((g) =>
        groupMatchesPipelineMode(g.pipeline_mode, pipelineMode),
      ),
    [groupsQuery.data, pipelineMode],
  );
  const effectiveGroupId =
    startGroupId && groups.some((g) => g.id === startGroupId) ? startGroupId : "";
  const chosenGroup = groups.find((g) => g.id === effectiveGroupId) ?? null;

  const reset = () => {
    setProjectTitle("");
    setStartGroupId("");
  };

  const chooseMode = (mode: PipelineMode) => {
    setPipelineMode(mode);
    // Группа, несовместимая с новой механикой, сбрасывается на «без группы».
    setStartGroupId((prev) => {
      if (!prev) return prev;
      const g = groups.find((x) => x.id === prev);
      return g && groupMatchesPipelineMode(g.pipeline_mode, mode) ? prev : "";
    });
  };

  const create = useMutation({
    mutationFn: async () => {
      const rawTitle = projectTitle.trim() || t("Новый проект");
      return api.createProject({
        title: rawTitle.slice(0, 120),
        topic: rawTitle,
        hero_mode: "auto",
        auto_mode: false,
        pipeline_mode: pipelineMode,
        sidebar_folder_id: folderId,
        start_group_id: effectiveGroupId || null,
      });
    },
    onSuccess: (p) => {
      const mode: PipelineMode = p.pipeline_mode === "v2" ? "v2" : "v1";
      // Синхронизируем выбранную механику с воркспейсом (без перезагрузки).
      setWorkspaceMode(mode);
      qc.invalidateQueries({ queryKey: ["projects"] });
      if (effectiveGroupId) {
        qc.invalidateQueries({ queryKey: ["project", p.id] });
        qc.invalidateQueries({ queryKey: ["project-run", p.id] });
      }
      onCreated(p);
      setOpen(false);
      reset();
      toast.success(
        chosenGroup
          ? t("Проект «{name}» создан, группа «{group}» вставлена", {
              name: projectDisplayName(p),
              group: t(chosenGroup.title),
            })
          : t("Проект «{name}» создан", { name: projectDisplayName(p) }),
      );
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  return (
    <Dialog
      open={open}
      onOpenChange={(v) => {
        setOpen(v);
        if (!v) reset();
      }}
    >
      {trigger ? <DialogTrigger asChild>{trigger}</DialogTrigger> : null}
      <DialogContent
        className="sm:max-w-[520px] max-h-[92vh] flex flex-col p-5 bg-zinc-950/95 border-white/10 shadow-[0_24px_80px_rgba(0,0,0,0.8)] [contain:paint] overflow-hidden"
        onPointerDownOutside={(e) => e.preventDefault()}
        onInteractOutside={(e) => e.preventDefault()}
      >
        <DialogHeader className="shrink-0 space-y-1 pb-3 border-b border-white/[0.08]">
          <div className="flex items-center gap-2">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-cyan-500/10 border border-cyan-400/20 text-cyan-400">
              <Film className="h-4 w-4" />
            </div>
            <div>
              <DialogTitle className="text-base font-bold tracking-tight text-white">
                {t("Новый проект")}
              </DialogTitle>
              <DialogDescription className="text-[11px] text-zinc-400">
                {t("Название, механика и стартовая группа. Режим закрепляется за проектом при создании.")}
              </DialogDescription>
            </div>
          </div>
        </DialogHeader>

        <div className="flex-1 overflow-y-auto pr-1 -mr-1 py-3 space-y-4">
          {/* Название */}
          <div className="space-y-1.5">
            <label
              htmlFor="new-project-title"
              className="text-[10px] font-semibold uppercase tracking-wider text-zinc-300"
            >
              {t("Название проекта")}
            </label>
            <Input
              id="new-project-title"
              data-project-title
              placeholder={t("Например: Киберпанк: Хроники мегаполиса")}
              value={projectTitle}
              onChange={(e) => setProjectTitle(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && projectTitle.trim() && !create.isPending) {
                  create.mutate();
                }
              }}
              className="h-9 bg-zinc-900/80 border-white/10 text-sm text-zinc-100 placeholder:text-zinc-500 focus-visible:ring-1 focus-visible:ring-cyan-500/50"
              autoFocus
            />
          </div>

          {/* Механика */}
          <div className="space-y-1.5">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-zinc-300">
              {t("Механика")}
            </div>
            <div className="grid grid-cols-2 gap-2" role="radiogroup" aria-label={t("Механика проекта")}>
              <button
                type="button"
                role="radio"
                aria-checked={pipelineMode === "v1"}
                data-mode="v1"
                onClick={() => chooseMode("v1")}
                className={cn(
                  "rounded-xl border px-3 py-2.5 text-left transition-all",
                  pipelineMode === "v1"
                    ? "border-cyan-400/50 bg-cyan-500/10 ring-1 ring-cyan-500/30"
                    : "border-white/10 bg-white/[0.02] hover:border-white/25",
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="flex items-center gap-1.5 text-xs font-semibold text-white">
                    <Layers className="h-3.5 w-3.5 text-cyan-300" />
                    {t("Классика")}
                  </span>
                  <span className="flex items-center gap-1 text-[10px] font-semibold text-cyan-300">
                    v1
                    {pipelineMode === "v1" && <Check className="h-3 w-3" />}
                  </span>
                </div>
                <p className="mt-1 text-[10px] leading-snug text-zinc-400">
                  {t("Линейный конвейер: идея → сценарий → раскадровка → кадры.")}
                </p>
              </button>
              <button
                type="button"
                role="radio"
                aria-checked={pipelineMode === "v2"}
                data-mode="v2"
                onClick={() => chooseMode("v2")}
                className={cn(
                  "rounded-xl border px-3 py-2.5 text-left transition-all",
                  pipelineMode === "v2"
                    ? "border-violet-400/50 bg-violet-500/10 ring-1 ring-violet-500/30"
                    : "border-white/10 bg-white/[0.02] hover:border-white/25",
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="flex items-center gap-1.5 text-xs font-semibold text-white">
                    <Clapperboard className="h-3.5 w-3.5 text-violet-300" />
                    {t("Режиссёрский монтаж")}
                  </span>
                  <span className="flex items-center gap-1 text-[10px] font-semibold text-violet-300">
                    v2
                    {pipelineMode === "v2" && <Check className="h-3 w-3" />}
                  </span>
                </div>
                <p className="mt-1 text-[10px] leading-snug text-zinc-400">
                  {t("Сцены, смысловые биты, дубли и монтажная доска.")}
                </p>
              </button>
            </div>
          </div>

          {/* Стартовая группа */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <span className="text-[10px] font-semibold uppercase tracking-wider text-zinc-300">
                {t("Стартовая группа нод")}
              </span>
              <span className="text-[10px] text-zinc-500">
                {groupsQuery.isLoading ? t("загрузка…") : t("необязательно")}
              </span>
            </div>
            <div
              className="max-h-[190px] space-y-1.5 overflow-y-auto pr-1"
              role="radiogroup"
              aria-label={t("Стартовая группа нод")}
            >
              <button
                type="button"
                role="radio"
                aria-checked={effectiveGroupId === ""}
                data-start-group="none"
                onClick={() => setStartGroupId("")}
                className={cn(
                  "flex w-full items-center justify-between gap-2 rounded-lg border px-2.5 py-2 text-left transition-colors",
                  effectiveGroupId === ""
                    ? "border-white/30 bg-white/[0.06]"
                    : "border-white/10 bg-white/[0.02] hover:border-white/25",
                )}
              >
                <span>
                  <span className="block text-xs font-medium text-zinc-100">{t("Без группы")}</span>
                  <span className="mt-0.5 block text-[10px] text-zinc-500">
                    {t("Создать проект с базовым канвасом механики")}
                  </span>
                </span>
                {effectiveGroupId === "" && <Check className="h-3.5 w-3.5 shrink-0 text-emerald-400" />}
              </button>

              {groups.map((g) => {
                const active = effectiveGroupId === g.id;
                return (
                  <button
                    key={g.id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    data-start-group={g.id}
                    onClick={() => setStartGroupId(g.id)}
                    className={cn(
                      "flex w-full items-start justify-between gap-2 rounded-lg border px-2.5 py-2 text-left transition-colors",
                      active
                        ? "border-teal-400/50 bg-teal-400/10"
                        : "border-white/10 bg-white/[0.02] hover:border-white/25",
                    )}
                  >
                    <span className="min-w-0">
                      <span className="flex flex-wrap items-center gap-1.5">
                        <span className="truncate text-xs font-medium text-zinc-100">{t(g.title)}</span>
                        <GroupModeBadge mode={g.pipeline_mode} />
                        <span className="text-[10px] text-zinc-500">{t("{n} нод", { n: g.node_count })}</span>
                      </span>
                      <span className="mt-0.5 line-clamp-1 block text-[10px] text-zinc-500">
                        {g.description ? t(g.description) : g.id}
                      </span>
                    </span>
                    {active && <Check className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />}
                  </button>
                );
              })}

              {!groupsQuery.isLoading && groups.length === 0 && (
                <div className="rounded-lg border border-dashed border-white/10 px-2.5 py-2 text-[10px] leading-snug text-zinc-500">
                  {t("Для механики {mode} совместимых групп нет — проект можно создать без группы.", {
                    mode: pipelineMode,
                  })}
                </div>
              )}
              {groupsQuery.isError && (
                <div className="text-[10px] text-amber-300">
                  {t("Не удалось загрузить группы: {error}", {
                    error: errorMessageFromUnknown(groupsQuery.error),
                  })}
                </div>
              )}
            </div>
          </div>
        </div>

        <DialogFooter className="shrink-0 pt-3 flex items-center justify-between sm:justify-between border-t border-white/[0.08]">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => {
              setOpen(false);
              reset();
            }}
            className="text-xs text-zinc-400 hover:text-white"
          >
            {t("Отмена")}
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={create.isPending || !projectTitle.trim()}
            onClick={() => create.mutate()}
            className={cn(
              "min-w-[150px] h-9 text-xs font-semibold text-white shadow-md rounded-xl transition-all disabled:opacity-40",
              pipelineMode === "v2"
                ? "bg-violet-600 hover:bg-violet-500 border border-violet-400/50 shadow-violet-900/30"
                : "bg-cyan-600 hover:bg-cyan-500 border border-cyan-400/50 shadow-cyan-900/30",
            )}
          >
            {create.isPending ? (
              <>
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                {t("Создание...")}
              </>
            ) : effectiveGroupId ? (
              t("Создать и вставить группу")
            ) : (
              t("Создать проект")
            )}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
