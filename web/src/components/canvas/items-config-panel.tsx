"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Loader2,
  Package,
  ChevronDown,
  ChevronRight,
  Save,
} from "lucide-react";
import { toast } from "sonner";
import { errorMessageFromUnknown } from "@/lib/error-message";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { useT } from "@/i18n/provider";

/**
 * Inline-редактор данных предметов (Items) прямо в ноде «Предметы».
 */
export function ItemsConfigPanel({
  projectId,
}: {
  projectId: number;
}) {
  const t = useT("canvas");
  const qc = useQueryClient();
  const [open, setOpen] = useState(true);
  const [showManual, setShowManual] = useState(false);

  const projectQ = useQuery({
    queryKey: ["project", projectId],
    queryFn: () => api.getProject(projectId),
    enabled: true,
  });

  const [count, setCount] = useState<number>(1);
  const [descriptions, setDescriptions] = useState<string[]>([""]);
  const lastSyncedHash = useRef("");
  const draftDirty = useRef(false);

  const projectHash = useMemo(() => {
    if (!projectQ.data) return "";
    return JSON.stringify({
      d: projectQ.data.item_descriptions,
    });
  }, [projectQ.data]);

  useEffect(() => {
    if (!projectQ.data) return;
    if (projectHash === lastSyncedHash.current) return;
    lastSyncedHash.current = projectHash;
    // Фоновый refetch не должен затирать уже набранный текст и закрывать
    // редактор: сохраняем черновик до успешной записи.
    if (draftDirty.current) return;
    const apiDescs = projectQ.data.item_descriptions ?? [];
    const n = Math.max(1, Math.min(50, apiDescs.length || 1));
    setCount(n);
    setDescriptions(
      Array.from({ length: n }, (_, i) => apiDescs[i] ?? "")
    );
  }, [projectHash, projectQ.data]);

  const setN = (n: number) => {
    draftDirty.current = true;
    const clamped = Math.max(1, Math.min(50, Math.floor(n) || 1));
    setCount(clamped);
    setDescriptions((prev) =>
      Array.from({ length: clamped }, (_, i) => prev[i] ?? "")
    );
  };

  const saveManual = useMutation({
    mutationFn: () =>
      api.patchProject(projectId, {
        item_descriptions: descriptions.map((s) => s.trim()),
      }),
    onSuccess: () => {
      draftDirty.current = false;
      qc.invalidateQueries({ queryKey: ["project", projectId] });
      setShowManual(false);
      toast.success(t("Описания предметов сохранены"));
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const canSaveManual =
    count >= 1 && descriptions.some((d) => d.trim().length >= 3);

  const apiDescs = (projectQ.data?.item_descriptions ?? []).filter(
    (d: string) => d.trim().length > 0
  );
  const savedCount = apiDescs.length;

  return (
    <div
      className="nodrag nopan nowheel border-t border-white/10 bg-transparent"
      onMouseDown={(e) => e.stopPropagation()}
      onWheel={(e) => e.stopPropagation()}
    >
      <button
        type="button"
        className="flex w-full items-center justify-between gap-2 px-3 py-1.5 text-[10px] text-foreground/80 transition hover:bg-white/[0.04]"
        onClick={() => setOpen((v) => !v)}
      >
        <span className="flex items-center gap-1.5">
          <Package className="h-3 w-3 text-muted-foreground" />
          {t("Предметы")}
          {savedCount > 0 ? (
            <span className="ml-1 text-muted-foreground font-mono">
              ({savedCount})
            </span>
          ) : null}
        </span>
        {open ? (
          <ChevronDown className="h-3 w-3 text-muted-foreground" />
        ) : (
          <ChevronRight className="h-3 w-3 text-muted-foreground" />
        )}
      </button>

      {open && (
        <div className="flex flex-col gap-2 px-3 pb-2.5">
          {savedCount > 0 && !showManual ? (
            <div className="flex flex-col gap-1.5">
              {apiDescs.map((desc: string, idx: number) => (
                <div
                  key={idx}
                  className="flex flex-col gap-1 rounded-md border border-white/10 bg-black/20 p-2"
                >
                  <span className="text-[10px] uppercase tracking-wider text-muted-foreground">
                    {t("Предмет {n}", { n: idx + 1 })}
                  </span>
                  <p className="text-[10.5px] leading-snug text-foreground/90">
                    {desc}
                  </p>
                </div>
              ))}
            </div>
          ) : null}

          <button
            type="button"
            className="flex items-center gap-1 text-[10px] text-muted-foreground hover:text-foreground"
            onClick={() => setShowManual((v) => !v)}
          >
            {showManual ? (
              <ChevronDown className="h-3 w-3" />
            ) : (
              <ChevronRight className="h-3 w-3" />
            )}
            {showManual
              ? t("Скрыть описание")
              : savedCount > 0
                ? t("Редактировать описание")
                : t("Ввести описание")}
            {savedCount > 0 ? (
              <span className="text-muted-foreground">· {savedCount}</span>
            ) : null}
          </button>

          {showManual && (
            <div className="flex flex-col gap-2 rounded-md border border-white/10 bg-black/20 p-2">
              <label className="flex items-center justify-between gap-2 text-[10px] text-muted-foreground">
                <span>{t("Сколько предметов")}</span>
                <Input
                  type="number"
                  min={1}
                  max={50}
                  value={count}
                  onChange={(e) => setN(Number(e.target.value))}
                  className="h-6 w-14 text-[11px]"
                />
              </label>

              {descriptions.map((desc, i) => (
                <div
                  key={i}
                  className="flex flex-col gap-1 rounded-md border border-white/10 bg-black/20 p-1.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[10px] uppercase tracking-wider text-muted-foreground">
                      {t("Предмет {n}", { n: i + 1 })}
                    </span>
                  </div>
                  <Textarea
                    value={desc}
                    placeholder={t("Опиши предмет: материал, форма, детали, свечение, эпоха…")}
                    onChange={(e) => {
                      draftDirty.current = true;
                      setDescriptions((prev) => {
                        const next = [...prev];
                        next[i] = e.target.value;
                        return next;
                      });
                    }}
                    className="min-h-[42px] resize-y text-[10.5px] leading-snug"
                    rows={2}
                  />
                </div>
              ))}

              <Button
                type="button"
                size="sm"
                className="h-7 w-32 self-center text-xs font-semibold bg-cyan-500 hover:bg-cyan-400 text-slate-950 shadow-md shadow-cyan-500/20 border-none transition-colors"
                disabled={!canSaveManual || saveManual.isPending}
                onClick={() => saveManual.mutate()}
              >
                {saveManual.isPending ? (
                  <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin text-slate-950" />
                ) : (
                  <Save className="mr-1.5 h-3.5 w-3.5 text-slate-950" />
                )}
                {t("Сохранить")}
              </Button>

              {!canSaveManual && (
                <p className="text-center text-[9px] text-muted-foreground">
                  {t("заполните описание хотя бы одного предмета")}
                </p>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}