"use client";

import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Loader2, PenLine, RotateCw, XCircle } from "lucide-react";
import { toast } from "sonner";
import { errorMessageFromUnknown } from "@/lib/error-message";
import { api } from "@/lib/api";
import {
  frameVisualHitlDecision,
  listPendingVisualHitl,
  type VisualHitlKind,
} from "@/lib/hitl-visual-bulk";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import { NodeCheckImageOverlay } from "@/components/studio/node-check-image-overlay";
import { cn } from "@/lib/utils";
import { useT } from "@/i18n/provider";

/** Код единицы проверки для кадра: номер кадра (`12`) или шот (`12-s2`). */
function frameCheckCode(frame: MediaFrameItem): string {
  const number = String(frame.number ?? "").trim() || String(frame.frame_id ?? "");
  const label = String(frame.label ?? "").trim();
  // Тот же ключ, что у node-check: `frame:<номер>-<shot_id>`, например
  // `frame:7-S7-K2`. Сокращать его до `frame:7` нельзя — история пустая.
  if (/^S\d+-K\d+(?:-END)?$/i.test(label)) return `${number}-${label}`;
  const shot = label.match(/^K(\d+)$/i)?.[1];
  return shot && Number(shot) > 1 ? `${number}-s${shot}` : number;
}

export type MediaFrameItem = {
  frame_id: number;
  number: number;
  /** Код кадра-шота (S1-K1…): у сцены несколько картинок. */
  label?: string | null;
  voiceover_text?: string | null;
  image_prompt?: string | null;
  animation_prompt?: string | null;
  status?: string;
  preview_url?: string | null;
};

const COLS = 3;

export function MediaFrameGallery({
  projectId,
  kind,
  items,
  showApproveButtons = false,
  visualKind = "approve_images",
  onFrameDecided,
}: {
  projectId: number;
  kind: "images" | "videos";
  items: MediaFrameItem[];
  showApproveButtons?: boolean;
  visualKind?: VisualHitlKind;
  onFrameDecided?: () => void;
}) {
  const tr = useT("canvas");
  const qc = useQueryClient();
  const [editFrame, setEditFrame] = useState<number | null>(null);
  const [editPrompt, setEditPrompt] = useState("");
  const [zoom, setZoom] = useState<MediaFrameItem | null>(null);

  const saveFramePrompt = useMutation({
    mutationFn: ({
      frameId,
      prompt,
    }: {
      frameId: number;
      prompt: string;
    }) =>
      api.patchFrame(projectId, frameId, {
        ...(kind === "images"
          ? { image_prompt: prompt }
          : { animation_prompt: prompt }),
      }),
    onSuccess: () => {
      toast.success(tr("Промт кадра сохранён"));
      qc.invalidateQueries({ queryKey: ["media-review", projectId, kind] });
      setEditFrame(null);
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const frameDecision = useMutation({
    mutationFn: ({
      frameId,
      decision,
    }: {
      frameId: number;
      decision: "approve" | "reject";
    }) => frameVisualHitlDecision(projectId, frameId, visualKind, decision),
    onSuccess: async () => {
      qc.invalidateQueries({ queryKey: ["media-review", projectId, kind] });
      qc.invalidateQueries({ queryKey: ["hitl", projectId] });
      onFrameDecided?.();
      const pending = await listPendingVisualHitl(projectId, visualKind);
      if (pending.length === 0) {
        toast.success(tr("Все кадры проверены — пайплайн может продолжить работу"));
      }
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const regenerateClip = useMutation({
    mutationFn: async (frameId: number) => {
      await api.regenerateFrameVideo(projectId, frameId);
      await api.runProjectStep(projectId, "video", { mode: "resume" });
    },
    onSuccess: () => {
      toast.success(tr("Перегенерация клипа запущена"));
      qc.invalidateQueries({ queryKey: ["media-review", projectId, "videos"] });
      qc.invalidateQueries({ queryKey: ["project", projectId] });
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  if (items.length === 0) {
    return (
      <p className="py-6 text-center text-sm text-muted-foreground">
        {tr("Нет кадров с превью. Дождись генерации или открой панель HITL.")}
      </p>
    );
  }

  return (
    <>
    <div
      className="grid gap-3"
      style={{ gridTemplateColumns: `repeat(${COLS}, minmax(0, 1fr))` }}
    >
      {items.map((frame) => {
        const approved =
          frame.status === "image_approved" || frame.status === "video_approved";
        const rejected = frame.status === "failed";
        return (
          <div
            key={frame.label ?? frame.frame_id}
            className="flex flex-col overflow-hidden rounded-xl border border-white/10 bg-black/40 backdrop-blur-md shadow-sm"
          >
            <div className="flex items-center justify-between border-b border-white/10 bg-white/[0.02] px-2.5 py-1.5">
              <Badge variant="muted" className="font-mono text-[10px] text-cyan-300">
                {frame.label ?? `#${frame.number}`}
              </Badge>
              <span className="text-[9px] text-muted-foreground">{frame.status}</span>
            </div>
            <div className="relative aspect-[9/16] max-h-48 bg-black/40">
              {kind === "images" && frame.preview_url ? <NodeCheckImageOverlay projectId={projectId} scope="frames" code={frameCheckCode(frame)} /> : null}
              {kind === "videos" ? (
                <video
                  src={frame.preview_url!}
                  controls
                  className="h-full w-full object-cover"
                />
              ) : (
                <button
                  type="button"
                  title={tr("Открыть изображение")}
                  aria-label={tr("Открыть изображение {label}", { label: frame.label ?? frame.number })}
                  className="block h-full w-full cursor-zoom-in bg-black/40"
                  onClick={() => setZoom(frame)}
                >
                  <img
                    src={frame.preview_url!}
                    alt={tr("Кадр {n}", { n: frame.number })}
                    className="h-full w-full object-cover"
                  />
                </button>
              )}
            </div>
            <p className="line-clamp-3 px-2.5 py-2 text-[11px] leading-snug text-zinc-300">
              {frame.voiceover_text}
            </p>
            <div className="flex gap-1.5 border-t border-white/10 bg-white/[0.01] p-1.5">
              <Button
                type="button"
                size="sm"
                variant="ghost"
                title={tr("Редактировать промпт")}
                className="h-7 flex-1 px-1 text-[10px] text-zinc-400 hover:text-cyan-300 hover:bg-cyan-950/30 rounded-lg"
                onClick={() => {
                  setEditFrame(frame.frame_id);
                  setEditPrompt(
                    (kind === "images"
                      ? frame.image_prompt
                      : frame.animation_prompt) ?? "",
                  );
                }}
              >
                <PenLine className="h-3 w-3" />
              </Button>
              {kind === "videos" && (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  title={tr("Перегенерировать клип кадра")}
                  className="h-7 px-2 text-[10px] text-zinc-400 hover:text-amber-300 hover:bg-amber-950/30 rounded-lg gap-1"
                  disabled={regenerateClip.isPending}
                  onClick={() => regenerateClip.mutate(frame.frame_id)}
                >
                  {regenerateClip.isPending && regenerateClip.variables === frame.frame_id ? (
                    <Loader2 className="h-3 w-3 animate-spin text-amber-400" />
                  ) : (
                    <RotateCw className="h-3 w-3" />
                  )}
                  <span className="hidden sm:inline">{tr("Перегенерировать")}</span>
                </Button>
              )}
              {frame.preview_url && (
                <a
                  href={frame.preview_url}
                  download
                  className="inline-flex h-7 flex-1 items-center justify-center rounded-lg text-[11px] font-bold text-cyan-400 hover:bg-cyan-950/30 transition-colors"
                >
                  ↓
                </a>
              )}
            </div>
            {showApproveButtons && kind === "images" && (
              <div className="flex gap-1.5 border-t border-white/10 bg-white/[0.01] p-1.5">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className={cn(
                    "h-7 flex-1 text-[10px] font-semibold text-red-300 hover:text-red-200 bg-red-950/25 border-red-500/30 rounded-lg hover:bg-red-900/40 transition-all",
                    rejected && "border-red-500/50 bg-red-950/50",
                  )}
                  disabled={frameDecision.isPending || rejected}
                  onClick={() =>
                    frameDecision.mutate({
                      frameId: frame.frame_id,
                      decision: "reject",
                    })
                  }
                >
                  {frameDecision.isPending ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    <XCircle className="h-3 w-3 text-red-400" />
                  )}
                  {rejected ? tr("Отклонено") : tr("Отклонить")}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  className={cn(
                    "h-7 flex-1 text-[10px] font-semibold text-emerald-200 bg-emerald-950/30 border border-emerald-500/40 rounded-lg hover:bg-emerald-900/50 shadow-sm shadow-emerald-500/20 transition-all",
                    approved && "bg-emerald-500/30 text-emerald-100 border-emerald-400",
                  )}
                  disabled={frameDecision.isPending || approved}
                  onClick={() =>
                    frameDecision.mutate({
                      frameId: frame.frame_id,
                      decision: "approve",
                    })
                  }
                >
                  {frameDecision.isPending ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    <CheckCircle2 className="h-3 w-3 text-emerald-400" />
                  )}
                  {approved ? tr("Одобрено") : tr("Одобрить")}
                </Button>
              </div>
            )}
            {editFrame === frame.frame_id && (
              <div className="border-t border-border p-2">
                <Textarea
                  value={editPrompt}
                  onChange={(e) => setEditPrompt(e.target.value)}
                  rows={3}
                  className="text-[10px]"
                />
                <Button
                  size="sm"
                  className="mt-1 h-7 w-full text-[10px]"
                  onClick={() =>
                    saveFramePrompt.mutate({
                      frameId: frame.frame_id,
                      prompt: editPrompt,
                    })
                  }
                >
                  {tr("Сохранить промт")}
                </Button>
              </div>
            )}
          </div>
        );
      })}
    </div>
      {zoom ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={tr("Просмотр изображения")}
          className="fixed inset-0 z-[300] flex items-center justify-center bg-black/85 p-4 backdrop-blur-sm"
          onClick={() => setZoom(null)}
        >
          <button
            type="button"
            aria-label={tr("Закрыть")}
            className="absolute right-4 top-4 flex h-9 w-9 items-center justify-center rounded-full border border-white/15 bg-black/50 text-lg text-white/80 hover:bg-white/10 hover:text-white"
            onClick={() => setZoom(null)}
          >
            ✕
          </button>
          <div
            className="flex max-h-[92vh] max-w-[96vw] flex-col items-center"
            onClick={(e) => e.stopPropagation()}
          >
            <img
              src={zoom.preview_url ?? ""}
              alt=""
              className="max-h-[88vh] max-w-[92vw] rounded-lg object-contain shadow-2xl"
            />
            <p className="mt-3 text-center text-sm font-medium text-white/90">
              {zoom.label ?? `#${zoom.number}`}
            </p>
          </div>
        </div>
      ) : null}
    </>
  );
}
