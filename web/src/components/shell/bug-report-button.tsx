"use client";

import { useEffect, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Download, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { errorMessageFromUnknown } from "@/lib/error-message";
import { CLIENT_STUDIO_VERSION } from "@/lib/studio-version";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";
import { useT } from "@/i18n/provider";
import { cn } from "@/lib/utils";
import { Bug } from "lucide-react";

const WINDOWS = [1, 5, 30, 60] as const;

function downloadTextFile(filename: string, content: string) {
  const blob = new Blob([content], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export function BugReportButton({
  projectId,
  projectSlug,
}: {
  projectId?: number | null;
  projectSlug?: string | null;
}) {
  const t = useT("shell");
  const [open, setOpen] = useState(false);
  const [description, setDescription] = useState("");
  const [minutes, setMinutes] = useState<(typeof WINDOWS)[number]>(5);

  const preview = useQuery({
    queryKey: ["bug-report-preview", minutes],
    queryFn: () => api.previewBugReport(minutes),
    enabled: open,
  });

  const save = useMutation({
    mutationFn: () =>
      api.createBugReport({
        description,
        minutes,
        projectId: projectId ?? undefined,
        projectSlug: projectSlug ?? undefined,
        studioVersion: CLIENT_STUDIO_VERSION,
      }),
    onSuccess: async (res) => {
      if (res.content && res.filename) {
        try {
          downloadTextFile(res.filename, res.content);
        } catch {
          /* файл уже в баги/ */
        }
      }
      try {
        await navigator.clipboard.writeText(res.clipboardPrompt);
        const logHint =
          (res.logChars ?? 0) > 0
            ? ` · ${t("логи {n} симв.", { n: res.logChars ?? 0 })}`
            : ` · ${t("логи пусты — проверьте data/*.log")}`;
        toast.success(t("Сохранено: {rel}{hint} · скачан + буфер", { rel: res.rel, hint: logHint }));
      } catch {
        toast.success(t("Сохранено: {rel}", { rel: res.rel }));
      }
      setDescription("");
      setOpen(false);
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  useEffect(() => {
    if (!open) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  const previewFiles = preview.data?.files || [];
  const previewChars = previewFiles.reduce((n, f) => n + (f.chars || 0), 0);

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="group flex w-[56px] flex-col items-center justify-center py-2 text-zinc-400 transition hover:text-white"
        title={t("Багрепорт: описание + логи → папка баги/ + скачать .md")}
      >
        <div className="flex h-8 w-8 items-center justify-center rounded-lg transition group-hover:bg-white/[0.06]">
          <Bug className="h-[18px] w-[18px]" />
        </div>
        <span className="mt-1 text-[10px] font-medium leading-none tracking-tight">{t("Баг")}</span>
      </button>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[90vh] max-w-lg overflow-y-auto border-rose-400/20">
          <DialogHeader>
            <DialogTitle>{t("Багрепорт")}</DialogTitle>
            <DialogDescription>
              {t("Описание + хвост логов сохраняются в")}{" "}
              <span className="font-mono text-foreground">баги/</span>
              {t(", файл скачивается в Downloads, промпт с логами — в буфер.")}
            </DialogDescription>
          </DialogHeader>

          <label className="block text-xs font-medium text-muted-foreground">
            {t("Что сломалось")}
            <Textarea
              className="mt-1.5 min-h-[110px] text-sm"
              placeholder={t("Шаги, ожидание, что увидели…")}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </label>

          <div>
            <p className="text-xs font-medium text-muted-foreground">{t("Окно логов")}</p>
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              {WINDOWS.map((m) => (
                <button
                  key={m}
                  type="button"
                  onClick={() => setMinutes(m)}
                  className={cn(
                    "rounded-md border px-2.5 py-1 text-[11px] font-medium transition",
                    minutes === m
                      ? "border-rose-400/70 bg-rose-500/25 text-rose-50 ring-1 ring-rose-400/40"
                      : "border-white/10 text-muted-foreground hover:border-white/20",
                  )}
                >
                  {minutes === m ? "✓ " : ""}
                  {m} {t("мин")}
                </button>
              ))}
            </div>
          </div>

          <div className="rounded-lg border border-white/10 bg-black/30 p-2">
            <p className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
              {t("Превью логов")}
              {!preview.isLoading && previewFiles.length
                ? ` · ${previewChars} ${t("симв.")}`
                : ""}
            </p>
            {preview.isLoading ? (
              <div className="flex items-center gap-2 py-4 text-xs text-muted-foreground">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                {t("Читаю логи…")}
              </div>
            ) : (
              <div className="max-h-40 space-y-2 overflow-y-auto font-mono text-[10px] leading-relaxed text-muted-foreground">
                {previewFiles.map((f) => (
                  <div key={f.name}>
                    <p className="text-foreground/80">
                      {f.name} · {f.chars} {t("симв.")}
                    </p>
                    <pre className="whitespace-pre-wrap break-all opacity-80">
                      {f.preview || t("(пусто)")}
                    </pre>
                  </div>
                ))}
                {!preview.isLoading && !previewFiles.length ? (
                  <p className="text-amber-200/90">
                    {t("Логи не найдены в data/ (studio-live.log, backend.log, backend-*.log)")}
                  </p>
                ) : null}
                {!preview.isLoading && previewFiles.length > 0 && previewChars === 0 ? (
                  <p className="text-amber-200/90">
                    {t("Файлы есть, но за выбранное окно строк нет — увеличьте окно (30/60 мин).")}
                  </p>
                ) : null}
              </div>
            )}
          </div>

          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={() => setOpen(false)}>
              {t("Отмена")}
            </Button>
            <Button
              type="button"
              variant="default"
              disabled={!description.trim() || save.isPending}
              onClick={() => save.mutate()}
              className="gap-2"
            >
              {save.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Download className="h-3.5 w-3.5" />
              )}
              {t("Сохранить и скачать")}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
