"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckSquare,
  ChevronDown,
  Eye,
  Loader2,
  Upload,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { errorMessageFromUnknown } from "@/lib/error-message";
import { Textarea } from "@/components/ui/textarea";
import { Button } from "@/components/ui/button";
import { ScrollArea } from "@/components/ui/scroll-area";
import { cn } from "@/lib/utils";
import { useT } from "@/i18n/provider";
import type { ExcelGptNodeConfig } from "@/lib/excel-gpt-config";
import {
  EMIT_OPTIONS,
  OUTPUT_OPTIONS,
  ROLE_OPTIONS,
  type OperatorEmitKind,
  type OperatorOutputMode,
  type OperatorRole,
} from "@/lib/gpt-operator";

export function ExcelGptSettingsPanel({
  projectId,
  nodeKey,
  config,
  onConfigChange,
}: {
  projectId: number;
  nodeKey: string;
  config: ExcelGptNodeConfig;
  onConfigChange: (patch: Partial<ExcelGptNodeConfig>) => void;
}) {
  const t = useT("studio-extra");
  const qc = useQueryClient();
  const resolve = useQuery({
    queryKey: ["gpt-operator-resolve", projectId, nodeKey],
    queryFn: () => api.resolveGptOperator(projectId, nodeKey),
  });

  const patch = useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      api.patchGptOperator(projectId, nodeKey, body),
    onSuccess: (res) => {
      if (res.resolve) {
        qc.setQueryData(["gpt-operator-resolve", projectId, nodeKey], res.resolve);
      }
      const cfg = res.resolve?.config || {};
      onConfigChange({
        workMode: (cfg.workMode as ExcelGptNodeConfig["workMode"]) || undefined,
        inputSource: (cfg.inputSource as ExcelGptNodeConfig["inputSource"]) || undefined,
        uploadedFileName: Array.isArray(cfg.uploadedFileNames)
          ? String(cfg.uploadedFileNames[0] || "")
          : undefined,
      });
      void qc.invalidateQueries({ queryKey: ["gpt-operator-resolve", projectId, nodeKey] });
      void qc.invalidateQueries({ queryKey: ["project", projectId] });
      window.setTimeout(() => {
        window.dispatchEvent(new CustomEvent("canvas-save-workflow"));
      }, 60);
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const data = resolve.data;
  const role = (data?.role || "assist") as OperatorRole;
  const checkMode = data?.checkMode === true;
  const checkFix = data?.checkFix !== false;
  const checkPromptSource =
    data?.checkPromptSource === "agent" ? "agent" : "upstream";
  const checkAgentStep = data?.checkAgentStep || null;
  const checkAgentFileName = data?.checkAgentFileName || null;
  const checkAgentChars = data?.checkAgentChars || 0;
  const outputMode = (data?.outputMode || "text") as OperatorOutputMode;
  const emitKinds = (data?.emitKinds?.length
    ? data.emitKinds
    : checkMode || role === "review" || role === "gate" || role === "compare"
      ? (["inputs", "reply_txt"] as OperatorEmitKind[])
      : (["result", "reply_txt"] as OperatorEmitKind[]));
  const sourcePrompts = data?.sourcePrompts || [];

  const project = useQuery({
    queryKey: ["project", projectId],
    queryFn: () => api.getProject(projectId),
    enabled: Boolean(projectId),
  });

  const [formatDraft, setFormatDraft] = useState("");
  const [formatDirty, setFormatDirty] = useState(false);
  useEffect(() => {
    if (!data || formatDirty) return;
    setFormatDraft(
      String(data.checkReportFormat || data.checkReportFormatDefault || ""),
    );
  }, [
    data,
    formatDirty,
    data?.checkReportFormat,
    data?.checkReportFormatDefault,
  ]);

  const agentFileRef = useRef<HTMLInputElement>(null);
  // Что смотрим в диалоге: финальный промт проверки / файл агента / промт источника.
  const [viewTarget, setViewTarget] = useState<
    { kind: "prompt" } | { kind: "agent" } | { kind: "source"; key: string } | null
  >(null);
  const agentFileView = useQuery({
    queryKey: ["check-agent-file", projectId, nodeKey],
    queryFn: () => api.getCheckAgentFile(projectId, nodeKey),
    enabled: viewTarget?.kind === "agent",
    staleTime: 10_000,
  });
  const viewSourceKey = viewTarget?.kind === "source" ? viewTarget.key : null;
  const sourcePromptView = useQuery({
    queryKey: ["check-source-prompt", projectId, nodeKey, viewSourceKey],
    queryFn: () => api.getGptOperatorSourcePrompt(projectId, nodeKey, viewSourceKey!),
    enabled: viewSourceKey !== null,
    staleTime: 10_000,
  });
  const checkPromptPreview = useQuery({
    queryKey: ["check-prompt-preview", projectId, nodeKey],
    queryFn: () => api.getCheckPromptPreview(projectId, nodeKey),
    enabled: viewTarget?.kind === "prompt",
    staleTime: 10_000,
  });
  const activeView =
    viewTarget?.kind === "prompt"
      ? checkPromptPreview
      : viewTarget?.kind === "agent"
        ? agentFileView
        : sourcePromptView;
  const viewOpen = viewTarget !== null;
  const viewLoading = activeView.isLoading;
  const viewError = activeView.isError ? activeView.error : null;
  const viewText = activeView.data?.text;
  const viewChars = activeView.data?.chars;
  const viewTitle =
    viewTarget?.kind === "prompt"
      ? t("Промт проверки — финальный, как уйдёт в GPT")
      : viewTarget?.kind === "source"
        ? `${viewTarget.key}${sourcePromptView.data?.variant ? ` · ${sourcePromptView.data.variant}` : ""}`
        : agentFileView.data?.fileName || checkAgentFileName || t("Агент проверки");
  const uploadAgent = useMutation({
    mutationFn: (file: File) => api.uploadCheckAgentFile(projectId, nodeKey, file),
    onSuccess: (res) => {
      toast.success(t("Агент: {fileName}", { fileName: res.fileName }));
      if (res.resolve) {
        qc.setQueryData(["gpt-operator-resolve", projectId, nodeKey], res.resolve);
      }
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });
  const clearAgent = useMutation({
    mutationFn: () => api.clearCheckAgentFile(projectId, nodeKey),
    onSuccess: (res) => {
      toast.success(t("Свой агент сброшен"));
      if (res.resolve) {
        qc.setQueryData(["gpt-operator-resolve", projectId, nodeKey], res.resolve);
      }
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const toggleEmit = (kind: OperatorEmitKind) => {
    const next = emitKinds.includes(kind)
      ? emitKinds.filter((k) => k !== kind)
      : [...emitKinds, kind];
    const safe = next.length ? next : (["result"] as OperatorEmitKind[]);
    patch.mutate({ emitKinds: safe, transport: "api" });
  };

  return (
    <div className="flex flex-col gap-4">
      {/* 3. Check Mode Section (Only when checkMode is active) */}
      {checkMode && (
        <section className="rounded-xl border border-cyan-500/25 bg-cyan-950/20 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-foreground flex items-center gap-1.5">
                <CheckSquare className="h-4 w-4 text-cyan-400" />
                {t("Параметры проверки и аудита")}
              </h3>
              <p className="mt-0.5 text-xs text-muted-foreground">
                {t("Отчёт check_report.txt пишется после запуска ▶.")}
              </p>
            </div>
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="text-xs text-muted-foreground hover:text-foreground"
              onClick={() =>
                patch.mutate({
                  checkMode: false,
                  role: "assist",
                  emitKinds: ["result", "reply_txt"],
                  outputMode: "project_file",
                  transport: "api",
                })
              }
            >
              {t("Отключить проверку")}
            </Button>
          </div>

          <div className="mt-3 flex flex-wrap gap-2">
            <Button
              type="button"
              size="sm"
              variant={checkFix ? "default" : "outline"}
              className={cn(checkFix && "bg-cyan-600 text-white hover:bg-cyan-500 border-cyan-500")}
              onClick={() => patch.mutate({ checkFix: true, transport: "api" })}
            >
              {t("Автоисправление (Чинить)")}
            </Button>
            <Button
              type="button"
              size="sm"
              variant={!checkFix ? "default" : "outline"}
              className={cn(!checkFix && "bg-cyan-600 text-white hover:bg-cyan-500 border-cyan-500")}
              onClick={() => patch.mutate({ checkFix: false, transport: "api" })}
            >
              {t("Только отчёт (Без записи)")}
            </Button>

            <Button
              type="button"
              size="sm"
              variant={viewTarget?.kind === "prompt" ? "outline" : "secondary"}
              className="gap-1.5"
              onClick={() =>
                setViewTarget(viewTarget?.kind === "prompt" ? null : { kind: "prompt" })
              }
            >
              <Eye className="h-3.5 w-3.5" />
              {t("Просмотр промпта проверки")}
            </Button>
          </div>

          {/* Criteria Sources */}
          <div className="mt-3.5 space-y-2 border-t border-white/5 pt-3">
            <p className="text-[11px] font-medium text-muted-foreground">
              {t("Откуда брать критерии проверки:")}
            </p>
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                size="sm"
                variant={checkPromptSource === "upstream" ? "default" : "outline"}
                className={cn(
                  checkPromptSource === "upstream" && "bg-cyan-600 text-white hover:bg-cyan-500 border-cyan-500",
                )}
                title={t("Активный мастер-промт ноды выше по стрелке")}
                onClick={() =>
                  patch.mutate({ checkPromptSource: "upstream", transport: "api" })
                }
              >
                {checkPromptSource === "upstream" ? "✓ " : ""}
                {t("Промпт источника (выше по стрелке)")}
              </Button>
              <Button
                type="button"
                size="sm"
                variant={checkPromptSource === "agent" ? "default" : "outline"}
                className={cn(
                  checkPromptSource === "agent" && "bg-cyan-600 text-white hover:bg-cyan-500 border-cyan-500",
                )}
                title={t("Свой .txt/.md или встроенный агент")}
                onClick={() =>
                  patch.mutate({ checkPromptSource: "agent", transport: "api" })
                }
              >
                {checkPromptSource === "agent" ? "✓ " : ""}
                {t("Готовый агент проверки")}
              </Button>
            </div>

            {checkPromptSource === "agent" ? (
              <div className="space-y-2 mt-2">
                <p className="text-[11px] text-muted-foreground">
                  {checkAgentFileName ? (
                    <>
                      {t("Файл:")} <span className="font-mono text-cyan-200">{checkAgentFileName}</span>
                      {checkAgentChars ? ` · ${t("{n} симв.", { n: checkAgentChars })}` : ""}
                    </>
                  ) : (
                    <>
                      {t("Встроенный:")} <span className="font-mono text-cyan-200">{checkAgentStep || "—"}</span>
                    </>
                  )}
                </p>
                <div className="flex flex-wrap gap-2">
                  <input
                    ref={agentFileRef}
                    type="file"
                    accept=".txt,.md,text/plain,text/markdown"
                    className="hidden"
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      e.target.value = "";
                      if (f) uploadAgent.mutate(f);
                    }}
                  />
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={uploadAgent.isPending}
                    onClick={() => agentFileRef.current?.click()}
                    className="gap-1.5"
                  >
                    {uploadAgent.isPending ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Upload className="h-3.5 w-3.5" />
                    )}
                    {t("Загрузить .txt / .md")}
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="gap-1.5"
                    onClick={() =>
                      setViewTarget(
                        viewTarget?.kind === "agent" ? null : { kind: "agent" },
                      )
                    }
                  >
                    <Eye className="h-3.5 w-3.5" />
                    {t("Просмотр агента")}
                  </Button>
                  {checkAgentFileName ? (
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      disabled={clearAgent.isPending}
                      onClick={() => clearAgent.mutate()}
                    >
                      {t("Сбросить")}
                    </Button>
                  ) : null}
                </div>
              </div>
            ) : (
              <ul className="space-y-1 text-[11px] mt-2">
                {sourcePrompts.length ? (
                  sourcePrompts.map((s) => (
                    <li
                      key={String(s.nodeKey)}
                      className={cn(
                        "flex items-center gap-1.5",
                        s.ok ? "text-emerald-300" : "text-destructive",
                      )}
                    >
                      <span className="min-w-0 flex-1 truncate">
                        {s.ok ? "✓" : "✗"} {s.nodeKey}
                        {s.variant ? ` · ${s.variant}` : ""}
                        {s.chars ? ` · ${t("{n} симв", { n: s.chars })}` : ""}
                        {s.error ? ` · ${s.error}` : ""}
                      </span>
                      {s.ok ? (
                        <button
                          type="button"
                          title={t("Просмотр промта источника")}
                          className="shrink-0 rounded p-0.5 text-muted-foreground transition hover:bg-white/10 hover:text-foreground"
                          onClick={() =>
                            setViewTarget({ kind: "source", key: String(s.nodeKey) })
                          }
                        >
                          <Eye className="h-3.5 w-3.5" />
                        </button>
                      ) : null}
                    </li>
                  ))
                ) : (
                  <li className="text-muted-foreground">{t("Нет входящих стрелок с промптами")}</li>
                )}
              </ul>
            )}
          </div>

          {/* Collapsible report format */}
          <details className="mt-3.5 rounded-lg border border-white/10 bg-black/20 p-3 group">
            <summary className="flex cursor-pointer items-center justify-between text-[11px] font-medium text-muted-foreground hover:text-foreground select-none">
              <span className="flex items-center gap-1.5">
                <span>{t("Шаблон формата отчёта GPT")}</span>
                {data?.checkReportFormatCustom ? (
                  <span className="text-amber-300 font-mono">{t("(свой)")}</span>
                ) : (
                  <span className="opacity-60 font-mono">{t("(стандартный)")}</span>
                )}
              </span>
              <ChevronDown className="h-3.5 w-3.5 transition group-open:rotate-180" />
            </summary>
            <div className="mt-3 space-y-2 border-t border-white/5 pt-2">
              <div className="flex flex-wrap items-center justify-end gap-1.5">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={patch.isPending || !formatDirty}
                  onClick={() => {
                    patch.mutate(
                      { checkReportFormat: formatDraft, transport: "api" },
                      {
                        onSuccess: () => {
                          setFormatDirty(false);
                          toast.success(t("Формат отчёта сохранён"));
                        },
                      },
                    );
                  }}
                >
                  {t("Сохранить")}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  disabled={patch.isPending}
                  onClick={() => {
                    const def = String(data?.checkReportFormatDefault || "");
                    setFormatDraft(def);
                    setFormatDirty(false);
                    patch.mutate(
                      { checkReportFormat: null, transport: "api" },
                      {
                        onSuccess: () => toast.success(t("Формат сброшен к дефолту")),
                      },
                    );
                  }}
                >
                  {t("Дефолт")}
                </Button>
              </div>
              <Textarea
                value={formatDraft}
                onChange={(e) => {
                  setFormatDraft(e.target.value);
                  setFormatDirty(true);
                }}
                rows={10}
                className="min-h-[160px] font-mono text-[11px] leading-snug"
                spellCheck={false}
              />
            </div>
          </details>
        </section>
      )}



      {/* 6. Text Preview Overlay */}
      {viewOpen ? (
        <section className="overflow-hidden rounded-xl border border-cyan-500/30 bg-black/40">
          <div className="flex items-center justify-between gap-2 border-b border-white/10 px-3 py-1.5 bg-white/[0.03]">
            <p className="min-w-0 truncate font-mono text-[11px] text-foreground">
              {viewTitle}
              {viewChars ? (
                <span className="text-muted-foreground"> · {t("{n} симв.", { n: viewChars })}</span>
              ) : null}
            </p>
            <button
              type="button"
              title={t("Скрыть")}
              className="shrink-0 rounded p-0.5 text-muted-foreground transition hover:bg-white/10 hover:text-foreground"
              onClick={() => setViewTarget(null)}
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
          <ScrollArea className="max-h-[55vh]">
            {viewLoading ? (
              <div className="flex items-center gap-2 p-4 text-xs text-muted-foreground">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                {t("Читаю файл…")}
              </div>
            ) : viewError ? (
              <p className="p-4 text-xs text-destructive">
                {errorMessageFromUnknown(viewError)}
              </p>
            ) : (
              <pre className="whitespace-pre-wrap p-4 font-mono text-[11px] leading-snug text-foreground/90">
                {viewText || ""}
              </pre>
            )}
          </ScrollArea>
        </section>
      ) : null}
    </div>
  );
}
