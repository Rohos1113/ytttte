"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Check,
  ChevronLeft,
  ChevronRight,
  Clock,
  Copy,
  Download,
  FileSpreadsheet,
  FileText,
  Film,
  Loader2,
  Maximize2,
  Plus,
  RefreshCw,
  Replace,
  Save,
  ScrollText,
  Sparkles,
  Trash2,
  Upload,
  Volume2,
} from "lucide-react";
import { toast } from "sonner";
import { errorMessageFromUnknown } from "@/lib/error-message";
import { toThumbnailUrl } from "@/lib/thumbnail-url";
import { api } from "@/lib/api";
import { composeItemText, itemAttrsMap, itemCode, resolveItemAttrs, type ItemAttrs } from "@/lib/item-characteristics";
export { composeItemText } from "@/lib/item-characteristics";
export type { ItemAttrs } from "@/lib/item-characteristics";
import { nodeTables } from "@/lib/node-tables";
import { shotPromptResults } from "@/lib/shot-prompt-results";
import type { NodeResultItem, NodeResultSnapshot } from "@/lib/node-result-resolver";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Input } from "@/components/ui/input";
import type { ProjectDetail } from "@/lib/types";
import { ScrollArea } from "@/components/ui/scroll-area";
import { cn } from "@/lib/utils";
import { NodeCheckImageOverlay } from "@/components/studio/node-check-image-overlay";
import { NodeSheetCheckPanel } from "@/components/studio/node-sheet-check-panel";
import { MediaFrameGallery, type MediaFrameItem } from "@/components/hitl/media-frame-gallery";
import { TopicEditor } from "@/components/inspector/topic-editor";
import {
  ROW_VOICEOVER_V8,
  SHEET_PLAN_V8,
} from "@/lib/xlsx-sheets";
import { NodeAudioMiniPlayer, ResultAudioCard } from "./custom-audio-player";
import { LightProfilesView, LitFramesView, LitLocationsView } from "./light-node-views";
import { useT } from "@/i18n/provider";

export function NodeResultViewBody({
  projectId,
  nodeKey,
  nodeType,
  snapshot,
  onHeroReplaced,
}: {
  projectId: number;
  nodeKey?: string | null;
  nodeType: string;
  snapshot: NodeResultSnapshot;
  onHeroReplaced?: () => void;
}) {
  if (/^n_excel_gpt_pk_light(?:_\d+)?$/.test(nodeKey ?? "")) {
    return <LightProfilesView projectId={projectId} />;
  }
  if (nodeType === "locations_light") {
    return <LitLocationsView projectId={projectId} nodeKey={nodeKey} />;
  }
  if (nodeType === "images_light") {
    return <LitFramesView projectId={projectId} nodeKey={nodeKey} />;
  }
  if (nodeType === "images" || nodeType === "hitl_images") {
    return <SceneImagesGalleryView projectId={projectId} />;
  }
  if (nodeType === "hero" || nodeType === "hitl_hero") {
    return <HeroResultsView projectId={projectId} nodeKey={nodeKey} items={snapshot.items} onHeroReplaced={onHeroReplaced} />;
  }
  if (nodeType === "items") {
    return <ItemResultsView projectId={projectId} nodeKey={nodeKey} items={snapshot.items} />;
  }
  if (nodeType === "locations") {
    return <LocationsResultsView projectId={projectId} />;
  }
  if (nodeType === "backgrounds") {
    return <BackgroundsResultsView projectId={projectId} nodeKey={nodeKey} items={snapshot.items} />;
  }
  switch (snapshot.viewMode) {
    case "director_plan":
    case "xlsx_general_plan":
      return (
        <DirectorPlanView
          projectId={projectId}
          nodeKey={nodeKey}
          nodeType={nodeType}
          snapshot={snapshot}
        />
      );
    case "voiceover_wide":
      return <VoiceoverWideView projectId={projectId} snapshot={snapshot} />;
    case "xlsx_split_row":
      return (
        <SplitRowView
          projectId={projectId}
          nodeKey={nodeKey}
          nodeType={nodeType}
        />
      );
    case "frame_prompts":
      return <FramePromptsView items={snapshot.items} />;
    case "frame_images":
      return (
        <FrameImagesView
          projectId={projectId}
          nodeType={nodeType}
          items={snapshot.items}
          onHeroReplaced={onHeroReplaced}
        />
      );
    case "frame_videos":
      if (nodeType === "videos" || nodeType === "hitl_videos") {
        return <SceneVideosGalleryView projectId={projectId} />;
      }
      return <FrameVideosView items={snapshot.items} />;
    case "topic_edit":
      return <TopicEditView projectId={projectId} snapshot={snapshot} />;
    case "html_report":
      return <ShotsReportView snapshot={snapshot} />;
    case "sfx_plan":
      return <SfxPlanView projectId={projectId} snapshot={snapshot} />;
    case "sfx_gen":
      return <SfxGenView projectId={projectId} snapshot={snapshot} />;
    default:
      if (nodeKey?.endsWith("_fw_report")) {
        return <ShotsReportView snapshot={snapshot} />;
      }
      if (nodeType === "sfx_plan") {
        return <SfxPlanView projectId={projectId} snapshot={snapshot} />;
      }
      if (nodeType === "sfx" || nodeType === "sfx_gen") {
        return <SfxGenView projectId={projectId} snapshot={snapshot} />;
      }
      if (
        nodeType === "excel_gpt" ||
        Boolean(nodeType?.startsWith("enrich_"))
      ) {
        return (
          <ExcelGptResultView
            projectId={projectId}
            nodeKey={nodeKey}
            nodeType={nodeType}
            snapshot={snapshot}
          />
        );
      }
      return (
        <DefaultResultView
          projectId={projectId}
          nodeKey={nodeKey}
          snapshot={snapshot}
        />
      );
  }
}

function LoadingBlock() {
  return (
    <div className="flex items-center justify-center py-12">
      <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
    </div>
  );
}

function isSplitRowLabel(text: string): boolean {
  const t = text.trim().toLowerCase();
  if (!t) return true;
  return (
    t === "закадровый текст" ||
    t === "закадровый" ||
    t === "voiceover" ||
    (t.includes("закадров") && t.length < 48)
  );
}

function XlsxUploadBar({
  projectId,
  nodeKey,
  nodeType,
}: {
  projectId: number;
  nodeKey?: string | null;
  nodeType?: string | null;
}) {
  const t = useT("canvas-results");
  const fileRef = useRef<HTMLInputElement>(null);
  const qc = useQueryClient();
  const isExcelGpt = nodeType === "excel_gpt" || Boolean(nodeType?.startsWith("enrich_"));
  const upload = useMutation({
    mutationFn: async (file: File) => {
      if (isExcelGpt && nodeKey) {
        await nodeTables.uploadTable(projectId, nodeKey, undefined, file);
        return { fileName: file.name, replacedXlsx: true as const };
      }
      await api.uploadProjectXlsx(projectId, file, {
        nodeKey: nodeKey ?? undefined,
      });
      return { fileName: file.name, replacedXlsx: true as const };
    },
    onSuccess: (res) => {
      const name =
        res && typeof res === "object" && "fileName" in res
          ? String((res as { fileName?: string }).fileName || "")
          : "";
      toast.success(
        isExcelGpt && name
          ? t("Excel подменён: {name}", { name })
          : t("Excel загружен"),
      );
      qc.invalidateQueries({ queryKey: ["project", projectId] });
      qc.invalidateQueries({ queryKey: ["xlsx-preview", projectId] });
      qc.invalidateQueries({ queryKey: ["xlsx-general-plan", projectId] });
      qc.invalidateQueries({ queryKey: ["xlsx-split-row", projectId] });
      qc.invalidateQueries({ queryKey: ["xlsx-sheets", projectId] });
      qc.invalidateQueries({ queryKey: ["v-menu-xlsx-preview", projectId] });
      qc.invalidateQueries({ queryKey: ["gpt-operator-resolve", projectId] });
      if (isExcelGpt && nodeKey) {
        void qc.invalidateQueries({ queryKey: ["node-tables", projectId, nodeKey] });
        void qc.invalidateQueries({ queryKey: ["node-llm-docs", projectId, nodeKey] });
        void qc.invalidateQueries({ queryKey: ["node-llm-doc", projectId, nodeKey] });
        void qc.invalidateQueries({ queryKey: ["frames", projectId] });
        void qc.invalidateQueries({ queryKey: ["project-assets", projectId] });
      }
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  return (
    <div className="mb-2 flex flex-wrap gap-2">
      <Button
        size="sm"
        variant="outline"
        onClick={() => fileRef.current?.click()}
        disabled={upload.isPending}
        className="h-8 gap-1.5 text-xs text-zinc-300 hover:text-white border-white/10 hover:bg-zinc-800"
      >
        {upload.isPending ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
        ) : (
          <Upload className="h-3.5 w-3.5" />
        )}
        {t("Загрузить файл")}
      </Button>
      <input
        ref={fileRef}
        type="file"
        accept=".xlsx,.xls"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) upload.mutate(f);
          e.target.value = "";
        }}
      />
    </div>
  );
}

function DirectorPlanView({
  projectId,
  nodeKey,
  nodeType,
  snapshot,
}: {
  projectId: number;
  nodeKey?: string | null;
  nodeType?: string | null;
  snapshot?: NodeResultSnapshot;
}) {
  const t = useT("canvas-results");
  const qc = useQueryClient();
  const project = useQuery({
    queryKey: ["project", projectId],
    queryFn: () => api.getProject(projectId),
  });

  const rawPlanText =
    project.data?.general_plan?.trim() ||
    snapshot?.items.find((i) => i.kind === "text")?.content?.trim() ||
    "";
  const [text, setText] = useState(rawPlanText);
  const [dirty, setDirty] = useState(false);
  const [copied, setCopied] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    if (!dirty && rawPlanText) {
      setText(rawPlanText);
    }
  }, [rawPlanText, dirty]);

  const save = useMutation({
    mutationFn: (body: string) =>
      api.patchProject(projectId, { general_plan: body }),
    onSuccess: (updated) => {
      const saved = (updated.general_plan ?? text).trim();
      setText(saved);
      setDirty(false);
      qc.setQueryData(["project", projectId], updated);
      toast.success(t("Сценарий успешно сохранён"));
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  // Hotkey Ctrl+S / Cmd+S
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "s") {
        e.preventDefault();
        if (dirty && !save.isPending) {
          save.mutate(text);
        }
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [dirty, text, save]);

  const handleCopy = async () => {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      toast.success(t("Сценарий скопирован в буфер обмена"));
      setTimeout(() => setCopied(false), 2000);
    } catch {
      toast.error(t("Не удалось скопировать текст"));
    }
  };

  const handleDownloadTxt = () => {
    if (!text) return;
    const topic = project.data?.topic?.slice(0, 30)?.trim() || "plan";
    const filename = `${topic.replace(/[^a-zA-Zа-яА-Я0-9_-]/g, "_")}_script.txt`;
    const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
    toast.success(t("Скачан файл {name}", { name: filename }));
  };

  const handleDownloadMd = () => {
    if (!text) return;
    const topic = project.data?.topic?.trim() || t("Режиссёрский сценарий");
    const filename = `${topic.slice(0, 30).replace(/[^a-zA-Zа-яА-Я0-9_-]/g, "_")}_script.md`;
    const mdContent = `# ${t("Режиссёрский сценарий")}: ${topic}\n\n${text}`;
    const blob = new Blob([mdContent], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
    toast.success(t("Скачан файл {name}", { name: filename }));
  };

  if (project.isLoading && !rawPlanText) return <LoadingBlock />;

  const charCount = text.length;
  const wordCount = text.trim() ? text.trim().split(/\s+/).length : 0;
  // Estimated reading / voiceover duration (~14 chars/sec or ~2.5 words/sec)
  const estSeconds = Math.round(wordCount / 2.5) || Math.round(charCount / 14);
  const estMin = Math.floor(estSeconds / 60);
  const estSecRem = estSeconds % 60;
  const estDuration = estMin > 0
    ? t("{min} мин {sec} сек", { min: estMin, sec: estSecRem })
    : t("{sec} сек", { sec: estSecRem });

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      {/* Top Director Bar */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-white/10 pb-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex items-center gap-2 rounded-lg bg-teal-500/10 border border-teal-500/30 px-3 py-1.5 text-xs font-semibold text-teal-300">
            <ScrollText className="h-4 w-4 text-teal-400" />
            <span>{t("Режиссёрский сценарий")}</span>
          </div>

          {dirty ? (
            <span className="flex items-center gap-1.5 rounded-full bg-amber-500/15 border border-amber-500/30 px-2.5 py-0.5 text-[11px] font-medium text-amber-300 animate-pulse">
              <span className="h-1.5 w-1.5 rounded-full bg-amber-400" />
              {t("Не сохранено (Ctrl+S)")}
            </span>
          ) : charCount > 0 ? (
            <span className="flex items-center gap-1.5 rounded-full bg-emerald-500/15 border border-emerald-500/30 px-2.5 py-0.5 text-[11px] font-medium text-emerald-300">
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
              {t("Синхронизировано")}
            </span>
          ) : null}

          {charCount > 0 && (
            <div className="hidden sm:flex items-center gap-2 rounded-lg bg-zinc-900/80 border border-white/5 px-2.5 py-1 text-xs text-zinc-400">
              <span className="text-zinc-200 font-mono font-medium">{charCount.toLocaleString("ru-RU")}</span>
              <span className="text-[11px] text-zinc-500">{t("симв.")}</span>
              <span className="text-zinc-600">·</span>
              <span className="text-zinc-200 font-mono font-medium">{wordCount}</span>
              <span className="text-[11px] text-zinc-500">{t("слов")}</span>
              <span className="text-zinc-600">·</span>
              <Clock className="h-3 w-3 text-zinc-400" />
              <span className="text-zinc-300 font-medium">≈ {estDuration}</span>
            </div>
          )}
        </div>

        {/* Action Buttons */}
        <div className="flex items-center gap-2">
          <Button
            size="sm"
            className={cn(
              "h-8 gap-1.5 text-xs font-medium transition-all",
              dirty
                ? "bg-gradient-to-r from-teal-500 to-emerald-600 hover:from-teal-400 hover:to-emerald-500 text-white shadow-md shadow-teal-500/20 border-0"
                : "bg-zinc-800 text-zinc-400 hover:text-zinc-200 border border-white/10"
            )}
            disabled={save.isPending || !dirty}
            onClick={() => save.mutate(text)}
            title={t("Сохранить сценарий в проект (Ctrl+S)")}
          >
            {save.isPending ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Save className="h-3.5 w-3.5" />
            )}
            {t("Сохранить")}
          </Button>

          <Button
            size="sm"
            variant="outline"
            className="h-8 gap-1.5 text-xs text-zinc-300 hover:text-white border-white/10 hover:bg-zinc-800"
            onClick={handleCopy}
            disabled={!text}
          >
            {copied ? (
              <Check className="h-3.5 w-3.5 text-emerald-400" />
            ) : (
              <Copy className="h-3.5 w-3.5" />
            )}
            {copied ? t("Скопировано") : t("Копировать")}
          </Button>

          <Button
            size="sm"
            variant="outline"
            className="h-8 gap-1.5 text-xs text-zinc-300 hover:text-white border-white/10 hover:bg-zinc-800"
            onClick={handleDownloadTxt}
            disabled={!text}
            title={t("Скачать сценарий в текстовом формате .txt")}
          >
            <Download className="h-3.5 w-3.5 text-zinc-400" />
            .txt
          </Button>

          <Button
            size="sm"
            variant="outline"
            className="h-8 gap-1.5 text-xs text-zinc-300 hover:text-white border-white/10 hover:bg-zinc-800"
            onClick={handleDownloadMd}
            disabled={!text}
            title={t("Скачать сценарий в формате Markdown .md")}
          >
            <Download className="h-3.5 w-3.5 text-zinc-400" />
            .md
          </Button>
        </div>
      </div>

      {/* Editor & Content */}
      {text || dirty ? (
        <div className="flex min-h-0 flex-1 flex-col gap-2">
          <Textarea
            ref={textareaRef}
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setDirty(true);
            }}
            className="min-h-[55vh] flex-1 resize-none rounded-xl border border-white/10 bg-zinc-950/80 p-5 font-mono text-xs sm:text-[13px] leading-relaxed text-zinc-200 placeholder:text-zinc-600 focus-visible:ring-1 focus-visible:ring-teal-500/50 focus-visible:border-teal-500/50 shadow-inner"
            placeholder={t(
              "Введите или отредактируйте режиссёрский сценарий ролика...\n\nСтруктура:\n1. Главная тема и хук\n2. Драматургическая идея\n3. Развитие сюжета и тезисы\n4. Кульминация и финал",
            )}
          />
        </div>
      ) : (
        <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-white/10 bg-black/30 py-20 px-4 text-center">
          <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-teal-500/10 border border-teal-500/20 text-teal-400 mb-4 shadow-lg shadow-teal-500/10">
            <ScrollText className="h-7 w-7" />
          </div>
          <p className="text-base font-semibold text-zinc-200">{t("Режиссёрский сценарий ещё не сгенерирован")}</p>
          <p className="mt-1.5 max-w-md text-xs text-zinc-400 leading-normal">
            {t("Запустите шаг «Сценарий» на канвасе для генерации через ИИ или начните писать план ролика вручную.")}
          </p>
          <Button
            size="sm"
            variant="outline"
            className="mt-5 h-8 gap-1.5 text-xs text-teal-300 border-teal-500/30 hover:bg-teal-500/10"
            onClick={() => {
              setText(" ");
              setDirty(true);
              setTimeout(() => textareaRef.current?.focus(), 50);
            }}
          >
            <Sparkles className="h-3.5 w-3.5" />
            {t("Написать сценарий вручную")}
          </Button>
        </div>
      )}
    </div>
  );
}

const GeneralPlanSheetView = DirectorPlanView;

function VoiceoverWideView({
  projectId,
  snapshot,
}: {
  projectId: number;
  snapshot: NodeResultSnapshot;
}) {
  const t = useT("canvas-results");
  const qc = useQueryClient();
  const textItem = snapshot.items.find((i) => i.kind === "text");
  const fileItem = snapshot.items.find((i) => i.downloadUrl);
  const [text, setText] = useState(textItem?.content ?? "");
  const [dirty, setDirty] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const fileText = useQuery({
    queryKey: ["voiceover-file", fileItem?.downloadUrl],
    queryFn: async () => {
      const res = await fetch(fileItem!.downloadUrl!);
      if (!res.ok) throw new Error(await res.text());
      return res.text();
    },
    enabled: Boolean(fileItem?.downloadUrl) && !textItem?.content && !dirty,
  });

  useEffect(() => {
    if (dirty) return;
    if (textItem?.content) setText(textItem.content);
    else if (fileText.data) setText(fileText.data);
  }, [textItem?.content, fileText.data, dirty]);

  const save = useMutation({
    mutationFn: (body: string) => api.patchProject(projectId, { script_text: body }),
    onSuccess: (updated) => {
      const saved = (updated.script_text ?? text).trim();
      setText(saved);
      setDirty(false);
      qc.setQueryData(["project", projectId], updated);
      toast.success(t("Текст сохранён"));
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      toast.success(t("Закадровый текст скопирован в буфер"));
      setTimeout(() => setCopied(false), 2000);
    } catch {
      toast.error(t("Не удалось скопировать текст"));
    }
  };

  if (fileText.isLoading && !text) return <LoadingBlock />;
  if (fileText.isError && !text) {
    return (
      <p className="py-8 text-center text-sm text-muted-foreground">
        {t("Не удалось загрузить voiceover.txt. Откройте проект заново или сохраните текст вручную.")}
      </p>
    );
  }

  const charCount = text.length;
  const wordCount = text.trim() ? text.trim().split(/\s+/).length : 0;
  const estSeconds = Math.round(charCount / 14);

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-white/10 pb-2">
        <div className="flex flex-wrap items-center gap-2">
          {fileItem?.downloadUrl && (
            <Button size="sm" variant="outline" className="h-8 gap-1.5 text-xs" asChild>
              <a href={fileItem.downloadUrl} download target="_blank" rel="noreferrer">
                <Download className="h-3.5 w-3.5" />
                {t("Скачать voiceover.txt")}
              </a>
            </Button>
          )}
          <Button
            size="sm"
            className="h-8 gap-1.5 text-xs bg-teal-600 hover:bg-teal-500 text-white shadow-sm"
            disabled={save.isPending}
            onClick={() => save.mutate(text)}
          >
            {save.isPending ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Save className="h-3.5 w-3.5" />
            )}
            {t("Сохранить текст")}
          </Button>
          <Button
            size="sm"
            variant="outline"
            className="h-8 gap-1.5 text-xs"
            onClick={handleCopy}
          >
            {copied ? (
              <Check className="h-3.5 w-3.5 text-emerald-400" />
            ) : (
              <Copy className="h-3.5 w-3.5" />
            )}
            {copied ? t("Скопировано") : t("Копировать")}
          </Button>
          <Button
            size="sm"
            variant="outline"
            className="h-8 gap-1.5 text-xs"
            onClick={() => fileRef.current?.click()}
          >
            <Upload className="h-3.5 w-3.5" />
            {t("Загрузить файл")}
          </Button>
          <input
            ref={fileRef}
            type="file"
            accept=".txt,text/plain"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (!f) return;
              const reader = new FileReader();
              reader.onload = () => {
                const body = String(reader.result ?? "");
                setText(body);
                save.mutate(body);
              };
              reader.readAsText(f, "utf-8");
              e.target.value = "";
            }}
          />
        </div>

        {charCount > 0 && (
          <div className="flex items-center gap-2 text-xs text-zinc-400">
            <span className="rounded bg-zinc-800 px-2 py-0.5 text-[11px] font-medium text-teal-300 border border-zinc-700/60">
              {charCount.toLocaleString("ru-RU")} {t("симв.")}
            </span>
            <span className="text-[11px] text-zinc-400">
              {t("{n} слов", { n: wordCount })}
            </span>
            <span className="text-[11px] text-zinc-500">
              ≈ {t("{n} сек (14 зн/сек)", { n: estSeconds })}
            </span>
          </div>
        )}
      </div>

      <Textarea
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          setDirty(true);
        }}
        className="min-h-[55vh] flex-1 resize-none rounded-lg border border-white/10 bg-black/40 p-4 font-mono text-xs leading-relaxed text-zinc-200 focus-visible:ring-1 focus-visible:ring-teal-500"
        placeholder={t("Закадровый текст…")}
      />
    </div>
  );
}

function SplitRowView({
  projectId,
  nodeKey,
  nodeType,
}: {
  projectId: number;
  nodeKey?: string | null;
  nodeType?: string | null;
}) {
  const t = useT("canvas-results");
  const qc = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const [copied, setCopied] = useState(false);
  const isExcelGpt = nodeType === "excel_gpt" || Boolean(nodeType?.startsWith("enrich_"));

  const upload = useMutation({
    mutationFn: async (file: File) => {
      if (isExcelGpt && nodeKey) {
        await nodeTables.uploadTable(projectId, nodeKey, undefined, file);
        return { fileName: file.name, replacedXlsx: true as const };
      }
      await api.uploadProjectXlsx(projectId, file, {
        nodeKey: nodeKey ?? undefined,
      });
      return { fileName: file.name, replacedXlsx: true as const };
    },
    onSuccess: (res) => {
      const name =
        res && typeof res === "object" && "fileName" in res
          ? String((res as { fileName?: string }).fileName || "")
          : "";
      toast.success(
        name ? t("Файл обновлён: {name}", { name }) : t("Файл загружен"),
      );
      qc.invalidateQueries({ queryKey: ["project", projectId] });
      qc.invalidateQueries({ queryKey: ["frames", projectId] });
      qc.invalidateQueries({ queryKey: ["xlsx-preview", projectId] });
      qc.invalidateQueries({ queryKey: ["xlsx-split-row", projectId] });
      qc.invalidateQueries({ queryKey: ["xlsx-sheets", projectId] });
      qc.invalidateQueries({ queryKey: ["v-menu-xlsx-preview", projectId] });
      qc.invalidateQueries({ queryKey: ["gpt-operator-resolve", projectId, nodeKey] });
      qc.invalidateQueries({ queryKey: ["node-tables", projectId, nodeKey] });
      qc.invalidateQueries({ queryKey: ["node-llm-docs", projectId, nodeKey] });
      qc.invalidateQueries({ queryKey: ["node-llm-doc", projectId, nodeKey] });
      qc.invalidateQueries({ queryKey: ["project-assets", projectId] });
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  // DB SoT: после replace_frames UI должен показывать кадры из БД, не stale xlsx/snapshot.
  const framesQ = useQuery({
    queryKey: ["frames", projectId],
    queryFn: () => api.listFrames(projectId),
    refetchInterval: 8000,
  });

  const row = useQuery({
    queryKey: ["xlsx-split-row", projectId, nodeKey ?? "live"],
    queryFn: () =>
      api.previewProjectXlsx(projectId, {
        sheet: SHEET_PLAN_V8,
        row: ROW_VOICEOVER_V8,
        maxCols: 300,
        nodeKey: nodeKey ?? undefined,
      }),
    enabled: (framesQ.data?.length ?? 0) < 2,
  });

  if (framesQ.isLoading) return <LoadingBlock />;

  const dbFrames = (framesQ.data ?? [])
    .slice()
    .sort((a, b) => a.number - b.number)
    .filter((f) => (f.voiceover_text || "").trim() && !f.attrs?.archived && f.number < 1_000_000);

  const isDb = dbFrames.length >= 2;
  const cells = row.data?.cells ?? [];
  const frameCells = cells
    .map((cell, colIndex) => ({ cell, colIndex }))
    .filter(({ cell }) => cell.trim() && !isSplitRowLabel(cell));

  if (!isDb && row.isLoading) return <LoadingBlock />;

  const items = isDb
    ? dbFrames.map((fr) => ({
        id: String(fr.id),
        number: fr.number,
        text: (fr.voiceover_text || "").trim(),
        subLabel: undefined as string | undefined,
      }))
    : frameCells.map(({ cell, colIndex }, idx) => ({
        id: `cell_${colIndex}`,
        number: idx + 1,
        text: cell.trim(),
        subLabel: t("кол. {n}", { n: colIndex + 1 }),
      }));

  if (items.length === 0) {
    return (
      <div className="flex flex-col gap-3 py-16 items-center justify-center text-center">
        <div className="flex h-12 w-12 items-center justify-center rounded-xl bg-zinc-800/80 border border-white/10 text-zinc-400 mb-2">
          <Film className="h-6 w-6" />
        </div>
        <p className="text-sm font-semibold text-zinc-200">{t("Кадры ещё не разбиты")}</p>
        <p className="text-xs text-muted-foreground max-w-sm leading-relaxed">
          {t("Запустите шаг «Разбивка» на канвасе для разделения текста на отдельные кадры ролика.")}
        </p>
        <Button
          size="sm"
          variant="outline"
          className="mt-3 h-8 gap-1.5 text-xs text-zinc-300 hover:text-white border-white/10 hover:bg-zinc-800"
          onClick={() => fileRef.current?.click()}
          disabled={upload.isPending}
        >
          {upload.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
          {t("Загрузить файл")}
        </Button>
        <input
          ref={fileRef}
          type="file"
          accept=".xlsx,.xls,.txt"
          className="hidden"
          onChange={(e) => {
            const f = e.target.files?.[0];
            if (f) upload.mutate(f);
            e.target.value = "";
          }}
        />
      </div>
    );
  }

  const totalFrames = items.length;
  const totalChars = items.reduce((acc, it) => acc + it.text.length, 0);
  const totalWords = items.reduce(
    (acc, it) => acc + (it.text ? it.text.split(/\s+/).length : 0),
    0,
  );
  const estSeconds = Math.round(totalWords / 2.5) || Math.round(totalChars / 14);
  const estMin = Math.floor(estSeconds / 60);
  const estSecRem = estSeconds % 60;
  const estTotalDuration = estMin > 0
    ? t("{min} мин {sec} сек", { min: estMin, sec: estSecRem })
    : t("{sec} сек", { sec: estSecRem });

  const handleCopyAll = () => {
    const fullText = items
      .map((it) => `${t("Кадр {n}:", { n: it.number })}\n${it.text}`)
      .join("\n\n");
    navigator.clipboard.writeText(fullText);
    setCopied(true);
    toast.success(t("Все кадры скопированы"));
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      {/* Top Action & Stats Bar */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-white/10 pb-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex items-center gap-2 rounded-lg bg-zinc-800/80 border border-white/10 px-3 py-1.5 text-xs font-semibold text-zinc-200">
            <Film className="h-3.5 w-3.5 text-zinc-400" />
            <span>{t("Раскадровка")}</span>
          </div>
          <div className="flex items-center gap-2 rounded-lg bg-zinc-900/80 border border-white/5 px-2.5 py-1 text-xs text-zinc-400">
            <span className="font-mono font-medium text-zinc-200">{totalFrames}</span>
            <span className="text-[11px] text-zinc-500">{t("кадров")}</span>
            <span className="text-zinc-600">·</span>
            <span className="font-mono font-medium text-zinc-200">{totalChars.toLocaleString("ru-RU")}</span>
            <span className="text-[11px] text-zinc-500">{t("симв.")}</span>
            <span className="text-zinc-600">·</span>
            <Clock className="h-3 w-3 text-zinc-400" />
            <span className="text-zinc-300 font-medium">≈ {estTotalDuration}</span>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            className="h-8 gap-1.5 text-xs text-zinc-300 hover:text-white border-white/10 hover:bg-zinc-800"
            onClick={handleCopyAll}
          >
            {copied ? (
              <Check className="h-3.5 w-3.5 text-emerald-400" />
            ) : (
              <Copy className="h-3.5 w-3.5" />
            )}
            {copied ? t("Скопировано") : t("Копировать всё")}
          </Button>

          <Button
            size="sm"
            variant="outline"
            className="h-8 gap-1.5 text-xs text-zinc-300 hover:text-white border-white/10 hover:bg-zinc-800"
            onClick={() => fileRef.current?.click()}
            disabled={upload.isPending}
          >
            {upload.isPending ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Upload className="h-3.5 w-3.5" />
            )}
            {t("Загрузить файл")}
          </Button>
          <input
            ref={fileRef}
            type="file"
            accept=".xlsx,.xls"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) upload.mutate(f);
              e.target.value = "";
            }}
          />
        </div>
      </div>

      {/* Vertical Cards Grid - scrolls DOWN */}
      <div className="min-h-0 flex-1 overflow-y-auto pr-1">
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3 pb-4">
          {items.map((it) => {
            const charCount = it.text.length;
            const estSec = Math.max(1, Math.round(charCount / 14));
            return (
              <div
                key={it.id}
                className="group relative flex flex-col justify-between rounded-xl border border-white/[0.08] bg-zinc-900/40 p-3.5 transition-all hover:border-white/20 hover:bg-zinc-900/70 shadow-sm"
              >
                <div className="flex items-center justify-between gap-2 border-b border-white/5 pb-2">
                  <div className="flex items-center gap-1.5">
                    <span className="inline-flex items-center rounded-md bg-white/[0.08] border border-white/10 px-2.5 py-0.5 font-mono text-xs font-semibold text-zinc-100">
                      {t("Кадр {n}", { n: it.number })}
                    </span>
                    {it.subLabel && (
                      <span className="text-[10px] text-zinc-500 font-mono">
                        {it.subLabel}
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-2 text-[11px] font-mono text-zinc-500">
                    <span>{t("{n} зн.", { n: charCount })}</span>
                    <span>·</span>
                    <span>{t("≈ {n}с", { n: estSec })}</span>
                  </div>
                </div>
                <p className="mt-2.5 whitespace-pre-wrap text-[13px] leading-relaxed text-zinc-200 font-normal select-text">
                  {it.text}
                </p>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

export function FramePromptsView({ items }: { items: NodeResultItem[] }) {
  const t = useT("canvas-results");
  const [selectedId, setSelectedId] = useState(items[0]?.id ?? "");
  const selected = items.find((i) => i.id === selectedId) ?? items[0];

  useEffect(() => {
    if (items[0]?.id) setSelectedId(items[0].id);
  }, [items]);

  return (
    <div className="grid min-h-0 flex-1 gap-3 md:grid-cols-[200px_1fr] md:items-stretch">
      <ScrollArea className="h-[65vh] rounded-lg border border-white/10">
        <div className="p-1">
          {items.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setSelectedId(item.id)}
              className={cn(
                "mb-1 w-full rounded-md px-2 py-2 text-left text-[11px] transition",
                selected?.id === item.id
                  ? "bg-white/10 text-white font-medium border border-white/15"
                  : "text-muted-foreground hover:bg-white/5",
              )}
            >
              {item.label}
            </button>
          ))}
        </div>
      </ScrollArea>
      {selected?.previewUrl ? (
        <div className="grid h-[65vh] min-h-0 grid-cols-1 gap-3 md:grid-cols-[260px_1fr]">
          <div className="flex flex-col gap-2 rounded-lg border border-white/10 bg-black/20 p-2.5">
            <div className="flex items-center justify-between">
              <span className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
                {t("Стартовый кадр (I2V)")}
              </span>
              <a
                href={selected.previewUrl}
                target="_blank"
                rel="noreferrer"
                className="text-[10px] text-muted-foreground hover:text-white underline"
              >
                {t("Открыть")}
              </a>
            </div>
            <div className="relative flex flex-1 items-center justify-center overflow-hidden rounded-md border border-white/5 bg-black/40">
              <img
                src={selected.previewUrl}
                alt={selected.label}
                className="h-full w-full object-contain"
              />
            </div>
          </div>
          <div className="flex flex-col gap-2 min-h-0">
            <span className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
              {t("Промпт движения (анимация)")}
            </span>
            <Textarea
              readOnly
              value={selected?.content ?? ""}
              className="flex-1 resize-none text-xs leading-relaxed"
            />
          </div>
        </div>
      ) : (
        <Textarea
          readOnly
          value={selected?.content ?? ""}
          className="h-[65vh] resize-none text-xs leading-relaxed"
        />
      )}
    </div>
  );
}

function LegacyHeroCharacterCard({ projectId, index, name, descriptions }: { projectId: number; index: number; name: string; descriptions: string[] }) {
  const t = useT("canvas-results");
  const qc = useQueryClient();
  const [draft, setDraft] = useState(name);
  useEffect(() => setDraft(name), [name]);
  const save = useMutation({
    mutationFn: () => {
      const next = [...descriptions];
      next[index] = draft;
      return api.patchProject(projectId, { hero_descriptions: next });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["project", projectId] });
      toast.success(t("Данные персонажа сохранены"));
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });
  return <div className="mt-2 w-full rounded-md border border-white/10 bg-black/25 p-2"><div className="mb-2 flex items-center justify-between gap-2"><span className="text-sm font-medium text-white">{t("Характеристики персонажа")}</span><span className="font-mono text-xs text-white/50">c{String(index + 1).padStart(2, "0")}</span></div><div className="flex flex-col gap-2"><label className="flex flex-col gap-1 text-xs text-white/60">{t("Имя и характеристики")}<Input value={draft} onChange={(e) => setDraft(e.target.value)} /></label><Button size="sm" variant="outline" disabled={draft === name || save.isPending} onClick={() => save.mutate()}>{save.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}{t("Сохранить")}</Button></div></div>;
}

function HeroCharacterCard({ projectId, entity }: { projectId: number; entity: import("@/lib/api").DbEntity }) {
  const t = useT("canvas-results");
  const qc = useQueryClient();
  const [name, setName] = useState(entity.name ?? "");
  const [fields, setFields] = useState({
    look: String(entity.attrs.look ?? entity.attrs["внешность"] ?? ""),
    size: String(entity.attrs.size ?? entity.attrs["размер"] ?? ""),
    clothes: String(entity.attrs.clothes ?? entity.attrs["одежда"] ?? ""),
    char: String(entity.attrs.char ?? entity.attrs["характер"] ?? ""),
    rules: String(entity.attrs.rules ?? entity.attrs["правила"] ?? ""),
  });
  useEffect(() => {
    setName(entity.name ?? "");
    setFields({
      look: String(entity.attrs.look ?? entity.attrs["внешность"] ?? ""),
      size: String(entity.attrs.size ?? entity.attrs["размер"] ?? ""),
      clothes: String(entity.attrs.clothes ?? entity.attrs["одежда"] ?? ""),
      char: String(entity.attrs.char ?? entity.attrs["характер"] ?? ""),
      rules: String(entity.attrs.rules ?? entity.attrs["правила"] ?? ""),
    });
  }, [entity]);
  const save = useMutation({
    mutationFn: () => api.dbPatchEntity(entity.id, { type: "character", code: entity.code, name, attrs: { ...entity.attrs, ...fields, "размер": fields.size } }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["db-graph", projectId] });
      toast.success(t("Данные персонажа сохранены"));
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });
  const dirty = name !== (entity.name ?? "") || fields.look !== String(entity.attrs.look ?? entity.attrs["внешность"] ?? "") || fields.size !== String(entity.attrs.size ?? entity.attrs["размер"] ?? "") || fields.clothes !== String(entity.attrs.clothes ?? entity.attrs["одежда"] ?? "") || fields.char !== String(entity.attrs.char ?? entity.attrs["характер"] ?? "") || fields.rules !== String(entity.attrs.rules ?? entity.attrs["правила"] ?? "");
  // Меню характеристик открыто сразу: клик по кнопке под картинкой должен
  // показывать поля, а не ещё одну строчку, которую надо раскрывать.
  const inputs = [["Внешность", "look"], ["Размер", "size"], ["Одежда", "clothes"], ["Характер", "char"], ["Правила", "rules"]] as const;
  return (
    <div className="mt-2 w-full rounded-md border border-white/10 bg-black/25 p-2">
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="text-sm font-medium text-white">{t("Характеристики персонажа")}</span>
        <span className="font-mono text-xs text-white/50">{entity.code || `#${entity.id}`}</span>
      </div>
      <div className="flex flex-col gap-2">
        <label className="flex flex-col gap-1 text-xs text-white/60">{t("Имя")}<Input value={name} onChange={(e) => setName(e.target.value)} /></label>
        {inputs.map(([label, key]) => <label key={key} className="flex w-full flex-col gap-1 text-xs text-white/60">{t(label)}<Textarea className="w-full" rows={2} value={fields[key]} onChange={(e) => setFields((v) => ({ ...v, [key]: e.target.value }))} /></label>)}
        <Button size="sm" variant="outline" disabled={!dirty || save.isPending} onClick={() => save.mutate()}>{save.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}{t("Сохранить")}</Button>
      </div>
    </div>
  );
}

/**
 * Персонажи: результаты сеткой по 2 в ряд. Пока картинки нет — на её месте
 * рамка 16:9 с подписью `empty`; когда картинка появилась, она показывается
 * в своём исходном формате (без обрезки и без принудительных пропорций).
 */
function heroSlotIndex(item: NodeResultItem, fallback: number): number {
  const raw = `${item.filePath ?? ""} ${item.label ?? ""} ${item.previewUrl ?? ""}`;
  const m = raw.match(/c(\d{1,3})\.(?:png|jpe?g|webp)/i);
  if (m) return Math.max(0, parseInt(m[1], 10) - 1);
  if (typeof item.frameNumber === "number" && item.frameNumber > 0) {
    return item.frameNumber - 1;
  }
  return fallback;
}

function entityIsArchived(entity: { attrs?: Record<string, unknown> }): boolean {
  const attrs = entity.attrs ?? {};
  return Boolean(attrs.archived || attrs.inactive);
}

function heroItemCode(item: NodeResultItem): string | null {
  const raw = `${item.filePath ?? ""} ${item.label ?? ""} ${item.previewUrl ?? ""}`;
  const m = raw.match(/c(\d{1,3})\.(?:png|jpe?g|webp)/i);
  return m ? `c${String(parseInt(m[1], 10)).padStart(2, "0")}` : null;
}

function HeroResultsView({
  projectId,
  nodeKey,
  items,
  onHeroReplaced,
}: {
  projectId: number;
  nodeKey?: string | null;
  items: NodeResultItem[];
  onHeroReplaced?: () => void;
}) {
  const t = useT("canvas-results");
  const qc = useQueryClient();
  const graph = useQuery({ queryKey: ["db-graph", projectId], queryFn: () => api.dbGraph(projectId) });
  const project = useQuery({ queryKey: ["project", projectId], queryFn: () => api.getProject(projectId) });
  const allCharacters = graph.data?.entities.filter((entity) => entity.type === "character") ?? [];
  // Архивные/инактивные карточки — старые дубли прошлого сценария: в ноде
  // «Персонажи» они не показываются и не считаются.
  const characters = allCharacters.filter((entity) => !entityIsArchived(entity));
  const legacyDescriptions = project.data?.hero_descriptions ?? [];
  const [zoom, setZoom] = useState<string | null>(null);
  const [openCard, setOpenCard] = useState<number | null>(null);

  const activeCodes = new Set(
    characters.map((entity) => (entity.code ?? "").trim().toLowerCase()).filter(Boolean),
  );
  const visibleItems = activeCodes.size
    ? items.filter((item) => {
        const code = heroItemCode(item);
        return code != null && activeCodes.has(code);
      })
    : items;

  const byIndex = new Map<number, NodeResultItem>();
  const byCode = new Map<string, NodeResultItem>();
  visibleItems.forEach((item, i) => {
    const idx = heroSlotIndex(item, i);
    if (!byIndex.has(idx)) byIndex.set(idx, item);
    const itemCode = heroItemCode(item);
    if (itemCode) {
      const key = itemCode.toLowerCase();
      if (!byCode.has(key)) byCode.set(key, item);
    }
  });
  const maxItemIdx = byIndex.size ? Math.max(...Array.from(byIndex.keys())) + 1 : 0;
  const total = characters.length > 0
    ? Math.max(characters.length, legacyDescriptions.length)
    : Math.max(legacyDescriptions.length, visibleItems.length, maxItemIdx);

  const addCharacter = useMutation({
    mutationFn: async () => {
      const used = new Set(characters.map((entity) => entity.code).filter(Boolean));
      let n = 1;
      while (used.has(`c${String(n).padStart(2, "0")}`)) n += 1;
      if (characters.length === 0 && legacyDescriptions.length > 0) {
        await api.patchProject(projectId, {
          hero_count: legacyDescriptions.length,
          hero_descriptions: [
            ...legacyDescriptions,
            t("Персонаж {n}", { n: legacyDescriptions.length + 1 }),
          ],
        });
        return { legacy: true as const };
      }
      await api.dbAddEntity(projectId, {
        type: "character",
        code: `c${String(n).padStart(2, "0")}`,
        name: t("Персонаж {n}", { n }),
        attrs: { look: "", clothes: "", char: "", rules: "" },
      });
      return { legacy: false as const };
    },
    onSuccess: async (result) => {
      if (result.legacy) await qc.invalidateQueries({ queryKey: ["project", projectId] });
      else await qc.invalidateQueries({ queryKey: ["db-graph", projectId] });
      toast.success(t("Персонаж добавлен"));
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const replaceHero = useMutation({
    mutationFn: ({ file, path, code }: { file: File; path?: string | null; code?: string }) =>
      api.replaceHeroImage(projectId, file, path ?? undefined, code),
    onSuccess: () => {
      toast.success(t("Референс персонажа загружен"));
      qc.invalidateQueries({ queryKey: ["project-assets", projectId] });
      qc.invalidateQueries({ queryKey: ["db-graph", projectId] });
      onHeroReplaced?.();
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  /** Перегенерация одной картинки: шаг hero дорисует только этого персонажа. */
  const regenHero = useMutation({
    mutationFn: async (code: string) => {
      const res = await api.regenerateHeroCharacter(projectId, code);
      // Excel-режим бэкенд уже запускает шаг сам. Для классического режима
      // запускаем его здесь один раз, чтобы не стартовать шаг дважды.
      let runStarted = res.started;
      if (!runStarted) {
        try {
          await api.runProjectStep(projectId, "hero", {
            nodeKey: nodeKey ?? undefined,
            mode: "resume",
          });
          runStarted = true;
        } catch {
          // Картинка уже снесена — шаг мог не пойти (нода не активна). Не роняем
          // всю операцию: подскажем запустить шаг кнопкой ▶.
          runStarted = false;
        }
      }
      return { ...res, runStarted };
    },
    onSuccess: (data) => {
      toast.success(
        data.runStarted
          ? t("Перегенерация {code} запущена", { code: data.code })
          : t("Картинка {code} сброшена — запусти шаг «Персонажи» кнопкой ▶", {
              code: data.code,
            }),
      );
      qc.invalidateQueries({ queryKey: ["project-assets", projectId] });
      qc.invalidateQueries({ queryKey: ["db-graph", projectId] });
      qc.invalidateQueries({ queryKey: ["project", projectId] });
      onHeroReplaced?.();
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const deleteHero = useMutation({
    mutationFn: (code: string) => api.deleteHeroCharacter(projectId, code),
    onSuccess: (data) => {
      toast.success(t("Персонаж {code} удалён", { code: data.code }));
      setOpenCard(null);
      qc.invalidateQueries({ queryKey: ["project-assets", projectId] });
      qc.invalidateQueries({ queryKey: ["db-graph", projectId] });
      qc.invalidateQueries({ queryKey: ["project", projectId] });
      onHeroReplaced?.();
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto pr-1 pb-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[11px] text-muted-foreground">
          {t("{done} из {total} готовы", {
            done: visibleItems.length,
            total: total || visibleItems.length,
          })}
        </span>
        <div className="ml-auto"><NodeSheetCheckPanel projectId={projectId} scope="heroes" /></div>
      </div>

      <div className="grid grid-cols-2 gap-3">
        {Array.from({ length: total }).map((_, i) => {
          const entity = characters[i];
          const code = entity?.code || `c${String(i + 1).padStart(2, "0")}`;
          // В списке персонажей есть пропуски ID (c03, c08, c23…).
          // Картинка лежит в файле cXX.png, поэтому в режиме Entity
          // привязываем её к описанию по коду, а не по позиции массива.
          const item = entity ? byCode.get(code.trim().toLowerCase()) : byIndex.get(i);
          return (
            <div
              key={`hero-slot-${i}`}
              className="flex flex-col gap-1.5 rounded-xl border border-white/10 bg-black/25 p-2"
            >
              <div
                className={cn(
                  "relative w-full overflow-hidden rounded-lg border bg-black/40",
                  item?.previewUrl ? "border-white/10" : "border-dashed border-white/15",
                )}
                style={item?.previewUrl ? undefined : { aspectRatio: "16 / 9" }}
              >
                {item?.previewUrl ? <NodeCheckImageOverlay projectId={projectId} scope="heroes" code={code} /> : null}
                {item?.previewUrl ? (
                  <button
                    type="button"
                    className="block w-full cursor-pointer"
                    title={t("Открыть на весь экран")}
                    onClick={() => setZoom(item.previewUrl ?? null)}
                  >
                    <img src={item.previewUrl} alt="" className="block h-auto w-full object-contain" loading="lazy" />
                  </button>
                ) : (
                  <div className="flex h-full w-full flex-col items-center justify-center gap-1 select-none">
                    <span className="text-[13px] uppercase tracking-[0.22em] text-white/30">empty</span>
                    <span className="text-[10px] tracking-[0.12em] text-white/20">16:9</span>
                  </div>
                )}
                <span
                  className="pointer-events-none absolute right-1.5 top-1.5 z-[2] rounded bg-black/75 px-1.5 py-0.5 font-mono text-[10px] font-medium tracking-wide text-white/90 backdrop-blur-sm"
                  title={t("ID персонажа")}
                >
                  {entity?.code || (legacyDescriptions[i] ? `c${String(i + 1).padStart(2, "0")}` : `#${i + 1}`)}
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                {entity || legacyDescriptions[i] ? (
                  <Button
                    size="sm"
                    variant="outline"
                    className="h-7 flex-1 gap-1.5 text-[11px]"
                    onClick={() => setOpenCard((cur) => (cur === i ? null : i))}
                  >
                    <ScrollText className="h-3.5 w-3.5" />
                    {t("Характеристики персонажа")}
                  </Button>
                ) : (
                  <span className="flex-1" />
                )}
                <button
                  type="button"
                  className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-white/15 text-white/60 hover:border-primary/60 hover:text-white disabled:opacity-50"
                  title={t("Перегенерировать этого персонажа")}
                  disabled={regenHero.isPending}
                  onClick={() => regenHero.mutate(code)}
                >
                  {regenHero.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
                </button>
                <label
                  className="flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-md border border-white/15 text-white/60 hover:border-white/35 hover:text-white"
                  title={t("Загрузить референс персонажа (картинку)")}
                >
                  {replaceHero.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
                  <input
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    className="hidden"
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) replaceHero.mutate({ file: f, path: item?.filePath ?? null, code });
                      e.target.value = "";
                    }}
                  />
                </label>
                {item?.downloadUrl ? (
                  <a
                    href={item.downloadUrl}
                    download
                    className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-white/15 text-white/50 hover:border-white/35 hover:text-white"
                    title={t("Скачать")}
                  >
                    <Download className="h-3.5 w-3.5" />
                  </a>
                ) : null}
                <button
                  type="button"
                  className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-rose-500/30 text-rose-300/80 hover:border-rose-400/60 hover:bg-rose-500/10 hover:text-rose-200"
                  title={t("Удалить персонажа")}
                  disabled={deleteHero.isPending}
                  onClick={() => {
                    if (
                      !window.confirm(
                        t("Удалить персонажа {code}? Картинка и запись в реестре тоже удалятся.", {
                          code,
                        }),
                      )
                    )
                      return;
                    deleteHero.mutate(code);
                  }}
                >
                  {deleteHero.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Trash2 className="h-3.5 w-3.5" />}
                </button>
              </div>
              {openCard === i ? (
                <div className="mt-1">
                  {entity ? (
                    <HeroCharacterCard projectId={projectId} entity={entity} />
                  ) : (
                    <LegacyHeroCharacterCard
                      projectId={projectId}
                      index={i}
                      name={legacyDescriptions[i]}
                      descriptions={legacyDescriptions}
                    />
                  )}
                </div>
              ) : null}
            </div>
          );
        })}
        <button
          type="button"
          data-hero-add-tile
          title={t("Добавить персонажа")}
          disabled={addCharacter.isPending || graph.isLoading}
          onClick={() => addCharacter.mutate()}
          className="group flex h-full min-h-[150px] flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed border-white/15 bg-black/20 transition-all duration-200 hover:border-primary/60 hover:bg-primary/5 hover:shadow-[0_0_28px_-8px_rgba(255,255,255,0.25)] disabled:cursor-not-allowed disabled:opacity-50"
        >
          {addCharacter.isPending ? (
            <Loader2 className="h-10 w-10 animate-spin text-white/50" />
          ) : (
            <Plus className="h-10 w-10 text-white/30 transition-transform duration-200 ease-out group-hover:scale-125 group-hover:text-white/75" />
          )}
          <span className="text-[11px] text-white/35 transition-colors group-hover:text-white/75">{t("Добавить персонажа")}</span>
        </button>
      </div>

      {zoom
        ? createPortal(
            <div
              className="fixed inset-0 z-[300] flex items-center justify-center bg-black/90 p-4 backdrop-blur-sm"
              onClick={() => setZoom(null)}
            >
              <div
                className="relative flex max-h-[95vh] max-w-[95vw] flex-col items-center justify-center"
                onClick={(e) => e.stopPropagation()}
              >
                <img src={zoom} alt="" className="max-h-[88vh] max-w-[92vw] rounded-lg object-contain shadow-2xl" />
                <div className="absolute right-2 top-2 flex items-center gap-2">
                  <Button size="sm" variant="secondary" className="h-8 gap-1.5 text-xs" asChild>
                    <a href={zoom} target="_blank" rel="noreferrer">
                      <Maximize2 className="h-3.5 w-3.5" />
                      {t("В новой вкладке")}
                    </a>
                  </Button>
                  <Button size="icon" variant="secondary" className="h-8 w-8" onClick={() => setZoom(null)}>
                    ✕
                  </Button>
                </div>
              </div>
            </div>,
            document.body,
          )
        : null}
    </div>
  );
}

/**
 * Фоны: та же сетка и то же меню, что у персонажей — карточка 16:9 на локацию,
 * код `f01` в углу, «Промт фона», «Перерисовать фон», «Загрузить свой PNG»,
 * «Скачать», клик по картинке — во весь экран. Плитки «Добавить» нет: список
 * локаций приходит из карточек ноды pk_backgrounds, а не заводится руками.
 */
function backgroundCodeFromItem(item: NodeResultItem, fallback: number): string {
  const raw = `${item.filePath ?? ""} ${item.id ?? ""} ${item.previewUrl ?? ""}`;
  const m = raw.match(/f(\d{1,3})\.png/i);
  if (m) return `f${m[1].padStart(2, "0")}`;
  return `#${fallback + 1}`;
}

function LocationsResultsView({ projectId }: { projectId: number }) {
  const t = useT("canvas-results");
  const qc = useQueryClient();
  const locations = useQuery({
    queryKey: ["project-locations", projectId],
    queryFn: () => api.listLocations(projectId),
    refetchInterval: 15_000,
  });
  const [zoom, setZoom] = useState<string | null>(null);
  const [promptCode, setPromptCode] = useState<string | null>(null);
  const items = locations.data?.items ?? [];
  const childItems = useMemo(() => items.filter((item) => item.child), [items]);
  const rootCount = locations.data?.locations ?? items.length - childItems.length;
  const childCount = locations.data?.children ?? childItems.length;
  const pendingChildCodes = childItems
    .filter((item) => !item.exists || item.stale || !item.current_settings_match)
    .map((item) => item.code);
  // Only children that actually need an image are sent; parents stay as references.
  const childRunCodes = pendingChildCodes.length ? pendingChildCodes : childItems.map((item) => item.code);
  const promptItem = items.find((item) => item.code === promptCode);
  // The saved generated prompt is authoritative; no synthesized prompt or translation.
  const promptText = promptItem?.prompt || promptItem?.selected_prompt || "";
  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ["project-locations", projectId] });
    void qc.invalidateQueries({ queryKey: ["project-assets", projectId] });
    void qc.invalidateQueries({ queryKey: ["project", projectId] });
  };
  const regenerate = useMutation({
    mutationFn: (code: string) => api.regenerateLocation(projectId, code),
    onSuccess: (_data, code) => {
      const child = items.find((item) => item.code === code)?.child;
      toast.success(child ? t("Дочерний фон обновлён") : t("Изображение локации обновлено"));
      invalidate();
    },
    onError: (error) => toast.error(errorMessageFromUnknown(error)),
  });
  const replace = useMutation({
    mutationFn: ({ code, file }: { code: string; file: File }) => api.replaceLocationImage(projectId, file, code),
    onSuccess: (_data, variables) => {
      const child = items.find((item) => item.code === variables.code)?.child;
      toast.success(child ? t("PNG дочернего фона загружен") : t("PNG локации загружен"));
      invalidate();
    },
    onError: (error) => toast.error(errorMessageFromUnknown(error)),
  });
  const runChildren = useMutation({
    mutationFn: () => api.generateChildLocations(projectId, childRunCodes),
    onSuccess: (data) => {
      toast.success(
        data.started
          ? t("Дочерние фоны запущены: {n}", { n: data.codes.length })
          : t("Дочерние фоны готовы: {n}", { n: data.codes.length }),
      );
      invalidate();
    },
    onError: (error) => toast.error(errorMessageFromUnknown(error)),
  });
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto pr-1 pb-4">
      <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
        <span>
          {t("{done} готово · {roots} локаций · {children} дочерних фонов", {
            done: locations.data?.ready ?? 0,
            roots: rootCount,
            children: childCount,
          })}
        </span>
        {locations.isFetching ? <Loader2 className="h-3 w-3 animate-spin" /> : null}
        {childCount > 0 ? (
          <Button
            size="sm"
            variant="outline"
            className="h-7 gap-1.5 text-[11px]"
            disabled={runChildren.isPending}
            title={t("Сгенерировать только дочерние фоны; родители не перерисовываются")}
            onClick={() => runChildren.mutate()}
          >
            {runChildren.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
            {t("Сгенерировать дочерние фоны ({n})", { n: childRunCodes.length })}
          </Button>
        ) : null}
        <div className="ml-auto"><NodeSheetCheckPanel projectId={projectId} scope="locations" /></div>
      </div>
      {locations.isError ? <p className="text-[13px] text-rose-300">{errorMessageFromUnknown(locations.error)}</p> : null}
      {!locations.isLoading && items.length === 0 ? <p className="px-1 text-[13px] text-white/50">{t("Карточки локаций пока не загружены.")}</p> : null}
      <div className="grid grid-cols-2 gap-3">
        {items.map((item) => (
          <div key={item.code} className={cn("flex flex-col gap-1.5 rounded-xl border bg-black/25 p-2", item.child ? "border-primary/25" : "border-white/10")}>
            <div className="flex items-center justify-between gap-2 text-[10px] text-muted-foreground">
              <span>{item.state === "ready" ? t("Готово") : item.state === "running" ? t("Генерация") : item.state === "error" ? t("Ошибка") : t("В ожидании")}</span>
              {item.child ? <span className="rounded bg-primary/15 px-1.5 py-0.5 text-[10px] font-medium text-primary">{t("Дочерний фон")}</span> : null}
              {item.dimensions ? <span>{item.dimensions.join(" × ")}</span> : null}
            </div>
            {item.child ? (
              <div className="truncate text-[10px] text-white/55" title={t("Родитель: {name}", { name: item.parent ?? "" })}>
                {t("Родитель: {name}", { name: item.parent_name || item.parent || "—" })}
              </div>
            ) : null}
            {item.error ? <p className="text-[11px] text-destructive">{item.error}</p> : null}
            {item.blocked && item.blocked_reason ? <p className="text-[11px] text-amber-300">{item.blocked_reason}</p> : null}
            {item.stale && item.stale_reason ? <p className="text-[11px] text-amber-300">{item.stale_reason}</p> : null}
            <div className="relative w-full overflow-hidden rounded-lg border border-white/10 bg-black/40" style={item.preview_url ? undefined : { aspectRatio: "9 / 16" }}>
              {item.preview_url ? <NodeCheckImageOverlay projectId={projectId} scope="locations" code={item.code} /> : null}
              {item.preview_url ? (
                <button type="button" className="block w-full cursor-pointer" title={t("Открыть на весь экран")} onClick={() => setZoom(item.preview_url ?? null)}>
                  <img src={item.preview_url} alt={item.name || item.location_id || item.code} className="block h-auto w-full object-contain" loading="lazy" />
                </button>
              ) : <div className="flex h-full items-center justify-center text-xs text-white/40">{t("Нет изображения")}</div>}
              <span className="pointer-events-none absolute right-1.5 top-1.5 z-[2] rounded bg-black/75 px-1.5 py-0.5 font-mono text-[10px] text-white/90 backdrop-blur-sm" title={item.child ? t("Дочерний фон") : t("Локация")}>{item.name || item.location_id || item.code}</span>
            </div>
            <div className="flex items-center gap-1.5">
              <Button size="sm" variant="outline" className="h-7 flex-1 gap-1.5 text-[11px]" title={item.child ? t("Промт дочернего фона") : t("Промт локации")} onClick={() => setPromptCode(item.code)}>
                <ScrollText className="h-3.5 w-3.5" />{item.child ? t("Промт дочернего фона") : t("Промт локации")}
              </Button>
              <button type="button" className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-white/15 text-white/60 hover:border-primary/60 hover:text-white disabled:opacity-50" title={item.child ? t("Перерисовать дочерний фон") : t("Перерисовать эту локацию")} disabled={regenerate.isPending || replace.isPending} onClick={() => regenerate.mutate(item.code)}>
                {regenerate.isPending && regenerate.variables === item.code ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
              </button>
              <label className={cn("flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-md border border-white/15 text-white/60 hover:border-white/35 hover:text-white", (replace.isPending || regenerate.isPending) && "pointer-events-none opacity-50")} title={item.child ? t("Загрузить PNG дочернего фона") : t("Загрузить свой PNG локации")}>
                {replace.isPending && replace.variables?.code === item.code ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
                <input type="file" accept="image/png,image/jpeg,image/webp" className="hidden" disabled={replace.isPending || regenerate.isPending} onChange={(e) => { const file = e.target.files?.[0]; if (file) replace.mutate({ code: item.code, file }); e.target.value = ""; }} />
              </label>
              {item.preview_url ? <a href={item.preview_url} download className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-white/15 text-white/50 hover:border-white/35 hover:text-white" title={t("Скачать")}><Download className="h-3.5 w-3.5" /></a> : null}
            </div>
          </div>
        ))}
      </div>
      {promptCode ? createPortal(
        <div className="fixed inset-0 z-[300] flex items-center justify-center bg-black/85 p-4 backdrop-blur-sm" onClick={() => setPromptCode(null)}>
          <div className="flex max-h-[88vh] w-[min(760px,94vw)] flex-col gap-3 overflow-y-auto rounded-xl border border-white/10 bg-[#0c0c0e] p-4 text-white" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between gap-3">
              <h4 className="text-[15px] font-semibold">
                {promptItem?.child
                  ? t("Промт дочернего фона {name}", { name: promptItem?.name || promptCode })
                  : t("Промт локации {name}", { name: promptItem?.name || promptCode })}
              </h4>
              <Button size="icon" variant="secondary" className="h-8 w-8" onClick={() => setPromptCode(null)}>✕</Button>
            </div>
            <div className="text-[11.5px] text-white/50">{t("символов: {n}", { n: promptText.length })}</div>
            <Textarea className="nowheel min-h-[260px] font-mono text-[12px] leading-snug" value={promptText} readOnly spellCheck={false} />
            {!promptText ? <p className="text-[13px] text-white/50">{t("Промт не сохранён.")}</p> : null}
            <Button size="sm" variant="outline" className="h-8 gap-1.5 self-start text-xs" disabled={!promptText} onClick={() => { void navigator.clipboard.writeText(promptText).then(() => toast.success(t("Промт скопирован")), (error) => toast.error(errorMessageFromUnknown(error))); }}><Copy className="h-3.5 w-3.5" />{t("Копировать")}</Button>
          </div>
        </div>, document.body,
      ) : null}
      {zoom ? createPortal(
        <div className="fixed inset-0 z-[300] flex items-center justify-center bg-black/90 p-4 backdrop-blur-sm" onClick={() => setZoom(null)}>
          <div className="relative flex max-h-[95vh] max-w-[95vw] flex-col items-center justify-center" onClick={(e) => e.stopPropagation()}>
            <img src={zoom} alt="" className="max-h-[88vh] max-w-[92vw] rounded-lg object-contain shadow-2xl" />
            <div className="absolute right-2 top-2 flex items-center gap-2">
              <Button size="sm" variant="secondary" className="h-8 gap-1.5 text-xs" asChild><a href={zoom} target="_blank" rel="noreferrer"><Maximize2 className="h-3.5 w-3.5" />{t("В новой вкладке")}</a></Button>
              <Button size="icon" variant="secondary" className="h-8 w-8" onClick={() => setZoom(null)}>✕</Button>
            </div>
          </div>
        </div>, document.body,
      ) : null}
    </div>
  );
}

function BackgroundsResultsView({
  projectId,
  nodeKey,
  items,
}: {
  projectId: number;
  nodeKey?: string | null;
  items: NodeResultItem[];
}) {
  const t = useT("canvas-results");
  const qc = useQueryClient();
  const styles = useQuery({
    queryKey: ["background-styles", projectId],
    queryFn: () => api.listBackgroundStyles(projectId),
    refetchInterval: 30_000,
  });
  const cards = useMemo(
    () => items.filter((item) => item.kind !== "text" && !item.id.startsWith("background_style")),
    [items],
  );
  const [zoom, setZoom] = useState<string | null>(null);
  const [promptCode, setPromptCode] = useState<string | null>(null);
  const bgPrompt = useQuery({
    queryKey: ["bg-prompt", projectId, promptCode],
    queryFn: () => api.getBackgroundPrompt(projectId, promptCode!),
    enabled: Boolean(promptCode),
  });

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["project-assets", projectId] });
    qc.invalidateQueries({ queryKey: ["project", projectId] });
    qc.invalidateQueries({ queryKey: ["background-styles", projectId] });
  };

  /** Перерисовка одной PNG: бэкенд рисует сразу и возвращает итоговый промт. */
  const regen = useMutation({
    mutationFn: (code: string) => api.regenerateBackground(projectId, code),
    onSuccess: (data) => {
      toast.success(t("Фон {code} перерисован", { code: data.code }));
      invalidate();
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const replace = useMutation({
    mutationFn: ({ file, code }: { file: File; code: string }) =>
      api.replaceBackgroundImage(projectId, file, code),
    onSuccess: () => {
      toast.success(t("PNG фона загружен"));
      invalidate();
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const styleName = styles.data?.style.name ?? "";

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto pr-1 pb-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[11px] text-muted-foreground">
          {cards.length ? t("{n} готово", { n: cards.length }) : t("фонов пока нет")}
        </span>
        <div className="ml-auto"><NodeSheetCheckPanel projectId={projectId} scope="backgrounds" /></div>
        {styleName ? (
          <span
            className="rounded bg-white/5 px-1.5 py-0.5 font-mono text-[10px] text-white/60"
            title={styles.data?.style.source ? t("источник: {name}", { name: styles.data.style.source }) : undefined}
          >
            {t("стиль: {name}", { name: styleName })}
          </span>
        ) : null}
      </div>

      {cards.length === 0 ? (
        <p className="px-1 text-[13px] text-white/50">
          {t("Фоны ещё не сгенерированы — запусти шаг «Фоны» кнопкой ▶.")}
        </p>
      ) : null}

      <div className="grid grid-cols-2 gap-3">
        {cards.map((item, i) => {
          const code = backgroundCodeFromItem(item, i);
          const hasCode = !code.startsWith("#");
          return (
            <div
              key={item.id || `bg-slot-${i}`}
              className="flex flex-col gap-1.5 rounded-xl border border-white/10 bg-black/25 p-2"
            >
              <div
                className={cn(
                  "relative w-full overflow-hidden rounded-lg border bg-black/40",
                  item.previewUrl ? "border-white/10" : "border-dashed border-white/15",
                )}
                style={item.previewUrl ? undefined : { aspectRatio: "16 / 9" }}
              >
                {item.previewUrl && hasCode ? <NodeCheckImageOverlay projectId={projectId} scope="backgrounds" code={code} /> : null}
                {item.previewUrl ? (
                  <button
                    type="button"
                    className="block w-full cursor-pointer"
                    title={t("Открыть на весь экран")}
                    onClick={() => setZoom(item.previewUrl ?? null)}
                  >
                    <img
                      src={item.previewUrl}
                      alt=""
                      className="block h-auto w-full object-contain"
                      loading="lazy"
                    />
                  </button>
                ) : (
                  <div className="flex h-full w-full flex-col items-center justify-center gap-1 select-none">
                    <span className="text-[13px] uppercase tracking-[0.22em] text-white/30">empty</span>
                    <span className="text-[10px] tracking-[0.12em] text-white/20">16:9</span>
                  </div>
                )}
                <span
                  className="pointer-events-none absolute right-1.5 top-1.5 z-[2] rounded bg-black/75 px-1.5 py-0.5 font-mono text-[10px] font-medium tracking-wide text-white/90 backdrop-blur-sm"
                  title={t("Код фона")}
                >
                  {code}
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                <Button
                  size="sm"
                  variant="outline"
                  className="h-7 flex-1 gap-1.5 text-[11px]"
                  disabled={!hasCode}
                  onClick={() => setPromptCode(hasCode ? code : null)}
                >
                  <ScrollText className="h-3.5 w-3.5" />
                  {t("Промт фона")}
                </Button>
                <button
                  type="button"
                  className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-white/15 text-white/60 hover:border-primary/60 hover:text-white disabled:opacity-50"
                  title={t("Перерисовать этот фон")}
                  disabled={!hasCode || regen.isPending}
                  onClick={() => regen.mutate(code)}
                >
                  {regen.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
                </button>
                <label
                  className={cn(
                    "flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-md border border-white/15 text-white/60 hover:border-white/35 hover:text-white",
                    (!hasCode || replace.isPending) && "pointer-events-none opacity-50",
                  )}
                  title={t("Загрузить свой PNG фона (перезапишет картинку локации)")}
                >
                  {replace.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
                  <input
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    className="hidden"
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f && hasCode) replace.mutate({ file: f, code });
                      e.target.value = "";
                    }}
                  />
                </label>
                {item.downloadUrl || item.previewUrl ? (
                  <a
                    href={item.downloadUrl || item.previewUrl || "#"}
                    download
                    className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-white/15 text-white/50 hover:border-white/35 hover:text-white"
                    title={t("Скачать")}
                  >
                    <Download className="h-3.5 w-3.5" />
                  </a>
                ) : null}
              </div>
            </div>
          );
        })}
      </div>

      {promptCode
        ? createPortal(
            <div
              className="fixed inset-0 z-[300] flex items-center justify-center bg-black/85 p-4 backdrop-blur-sm"
              onClick={() => setPromptCode(null)}
            >
              <div
                className="flex max-h-[88vh] w-[min(760px,94vw)] flex-col gap-3 overflow-y-auto rounded-xl border border-white/10 bg-[#0c0c0e] p-4 text-white"
                onClick={(e) => e.stopPropagation()}
              >
                <div className="flex items-center justify-between gap-3">
                  <h4 className="text-[15px] font-semibold">{t("Промт фона {code}", { code: promptCode })}</h4>
                  <Button size="icon" variant="secondary" className="h-8 w-8" onClick={() => setPromptCode(null)}>
                    ✕
                  </Button>
                </div>
                {bgPrompt.isLoading ? (
                  <div className="flex items-center gap-2 text-[13px] text-white/60">
                    <Loader2 className="h-4 w-4 animate-spin" /> {t("Читаю промт…")}
                  </div>
                ) : bgPrompt.isError ? (
                  <p className="text-[13px] text-rose-300">{t("Промт не прочитался.")}</p>
                ) : (
                  <>
                    <div className="text-[11.5px] text-white/50">
                      {t("стиль: {name}", { name: bgPrompt.data?.style || "—" })} · {t("символов: {n}", { n: bgPrompt.data?.final_prompt_chars ?? 0 })}
                    </div>
                    <Textarea
                      className="nowheel min-h-[260px] font-mono text-[12px] leading-snug"
                      value={bgPrompt.data?.final_prompt ?? ""}
                      readOnly
                      spellCheck={false}
                    />
                    <div className="text-[11px] text-white/40">
                      {t("Карточка локации + STYLE-блок — ровно это уходит в генерацию.")}
                    </div>
                  </>
                )}
              </div>
            </div>,
            document.body,
          )
        : null}

      {zoom
        ? createPortal(
            <div
              className="fixed inset-0 z-[300] flex items-center justify-center bg-black/90 p-4 backdrop-blur-sm"
              onClick={() => setZoom(null)}
            >
              <div
                className="relative flex max-h-[95vh] max-w-[95vw] flex-col items-center justify-center"
                onClick={(e) => e.stopPropagation()}
              >
                <img src={zoom} alt="" className="max-h-[88vh] max-w-[92vw] rounded-lg object-contain shadow-2xl" />
                <div className="absolute right-2 top-2 flex items-center gap-2">
                  <Button size="sm" variant="secondary" className="h-8 gap-1.5 text-xs" asChild>
                    <a href={zoom} target="_blank" rel="noreferrer">
                      <Maximize2 className="h-3.5 w-3.5" />
                      {t("В новой вкладке")}
                    </a>
                  </Button>
                  <Button size="icon" variant="secondary" className="h-8 w-8" onClick={() => setZoom(null)}>
                    ✕
                  </Button>
                </div>
              </div>
            </div>,
            document.body,
          )
        : null}
    </div>
  );
}

/**
 * Предметы: та же раскладка, что и у персонажей — сетка по 2 в ряд, рамка
 * 16:9 пока картинки нет, ID в углу, под картинкой кнопка «Характеристики
 * предмета» (раскрывает данные предмета), перегенерация, загрузка референса,
 * скачивание, удаление и плитка «Добавить предмет».
 */
function itemIndexFromRaw(raw: string): number | null {
  const m = raw.match(/predmet(\d+)/i);
  if (m) {
    const n = parseInt(m[1], 10);
    return Number.isFinite(n) && n > 0 ? n : null;
  }
  return null;
}

function ItemDetailsCard({
  projectId,
  index,
  descriptions,
  attrs,
  attrsMap,
}: {
  projectId: number;
  index: number;
  descriptions: string[];
  attrs: ItemAttrs;
  attrsMap: Record<string, ItemAttrs>;
}) {
  const t = useT("canvas-results");
  const qc = useQueryClient();
  const serverName = attrs.name ?? "";
  const serverDescription = attrs.description ?? descriptions[index - 1] ?? "";
  const serverLook = attrs.look ?? "";
  const [name, setName] = useState(serverName);
  const [description, setDescription] = useState(serverDescription);
  const [look, setLook] = useState(serverLook);
  const [dirty, setDirty] = useState(false);
  const syncedIndex = useRef(index);
  const current: ItemAttrs = { name, description, look };

  useEffect(() => {
    if (syncedIndex.current !== index) {
      syncedIndex.current = index;
      setName(serverName);
      setDescription(serverDescription);
      setLook(serverLook);
      setDirty(false);
      return;
    }
    // Защищаем только реально исправленный черновик. Фоновое получение
    // графа/проекта должно поправить нетронутый устаревший текст.
    if (dirty) return;
    setName(serverName);
    setDescription(serverDescription);
    setLook(serverLook);
  }, [index, serverName, serverDescription, serverLook, dirty]);

  const save = useMutation({
    mutationFn: async () => {
      const nextDescriptions = [...descriptions];
      while (nextDescriptions.length < index) nextDescriptions.push("");
      // Пишем ровно то, что осталось в полях: очистка тоже должна сохраняться.
      nextDescriptions[index - 1] = composeItemText(current);
      return api.patchProject(projectId, {
        item_descriptions: nextDescriptions,
        meta: { item_attrs: { ...attrsMap, [String(index)]: current } },
      });
    },
    onSuccess: () => {
      setDirty(false);
      qc.invalidateQueries({ queryKey: ["project", projectId] });
      toast.success(t("Данные предмета сохранены"));
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  return (
    <div className="mt-2 w-full rounded-md border border-white/10 bg-black/25 p-2">
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="text-sm font-medium text-white">{t("Характеристики предмета")}</span>
        <span className="font-mono text-xs text-white/50">{itemCode(index)}</span>
      </div>
      {!composeItemText(attrs) ? (
        <p role="status" className="mb-2 text-xs text-amber-200">
          {t("Характеристики не сохранены. Заполните их вручную или повторно извлеките предметы из исходных данных.")}
        </p>
      ) : null}
      <div className="flex flex-col gap-2">
        <label className="flex flex-col gap-1 text-xs text-white/60">
          {t("Название")}
          <Input
            value={name}
            onChange={(e) => {
              setName(e.target.value);
              setDirty(true);
            }}
            placeholder={t("Например: старый фотоаппарат")}
          />
        </label>
        <label className="flex flex-col gap-1 text-xs text-white/60">
          {t("Описание")}
          <Textarea
            className="w-full"
            rows={3}
            value={description}
            onChange={(e) => {
              setDescription(e.target.value);
              setDirty(true);
            }}
            placeholder={t("Что это за предмет и какую роль играет в ролике")}
          />
        </label>
        <label className="flex flex-col gap-1 text-xs text-white/60">
          {t("Внешний вид")}
          <Textarea
            className="w-full"
            rows={2}
            value={look}
            onChange={(e) => {
              setLook(e.target.value);
              setDirty(true);
            }}
            placeholder={t("Материал, цвет, размер, состояние")}
          />
        </label>
        <Button size="sm" variant="outline" disabled={!dirty || save.isPending} onClick={() => save.mutate()}>
          {save.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
          {t("Сохранить")}
        </Button>
      </div>
    </div>
  );
}

function ItemResultsView({
  projectId,
  nodeKey,
  items,
}: {
  projectId: number;
  nodeKey?: string | null;
  items: NodeResultItem[];
}) {
  const t = useT("canvas-results");
  const qc = useQueryClient();
  const project = useQuery({ queryKey: ["project", projectId], queryFn: () => api.getProject(projectId) });
  const assets = useQuery({
    queryKey: ["project-assets", projectId, "items"],
    queryFn: () => api.listProjectAssets(projectId, "items"),
    refetchInterval: 8000,
  });
  const graph = useQuery({ queryKey: ["db-graph", projectId], queryFn: () => api.dbGraph(projectId) });
  const descriptions = project.data?.item_descriptions ?? [];
  const attrsMap = itemAttrsMap(project.data);
  const [zoom, setZoom] = useState<string | null>(null);
  const [openCard, setOpenCard] = useState<number | null>(null);

  // Только предметы: kind item_* или файл items/predmetN.png.
  const images = useMemo(() => {
    const rows: { index: number; previewUrl: string; filePath: string | null; downloadUrl: string | null }[] = [];
    const push = (raw: string, previewUrl: string | null, filePath: string | null) => {
      const idx = itemIndexFromRaw(`${raw} ${filePath ?? ""}`);
      if (!idx || !previewUrl) return;
      if (rows.some((r) => r.index === idx)) return;
      rows.push({
        index: idx,
        previewUrl,
        filePath,
        downloadUrl: previewUrl.includes("/api/files?path=") ? `${previewUrl}&download=1` : previewUrl,
      });
    };
    for (const a of assets.data ?? []) {
      if (!`${a.kind}`.includes("item")) continue;
      push(`${a.kind} ${a.path ?? ""}`, a.preview_url, a.path ?? null);
    }
    for (const it of items) {
      push(`${it.label ?? ""} ${it.id ?? ""}`, it.previewUrl ?? null, it.filePath ?? null);
    }
    return rows.sort((a, b) => a.index - b.index);
  }, [assets.data, items]);

  const byIndex = new Map(images.map((img) => [img.index, img]));
  const maxReady = images.length ? Math.max(...images.map((i) => i.index)) : 0;
  const total = Math.max(descriptions.length, maxReady, 0);

  const addItem = useMutation({
    mutationFn: async () => {
      const nextDescriptions = [...descriptions];
      const nextIndex = nextDescriptions.length + 1;
      const attrs: ItemAttrs = { name: t("Предмет {n}", { n: nextIndex }), description: "", look: "" };
      nextDescriptions.push(composeItemText(attrs));
      return api.patchProject(projectId, {
        item_descriptions: nextDescriptions,
        meta: { item_attrs: { ...attrsMap, [String(nextIndex)]: attrs } },
      });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["project", projectId] });
      toast.success(t("Предмет добавлен"));
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  /** Перегенерация одной картинки: шаг items дорисует только этот предмет. */
  const regenItem = useMutation({
    mutationFn: async (index: number) => {
      const res = await api.regenerateItem(projectId, index);
      let runStarted = true;
      try {
        await api.runProjectStep(projectId, "items", { nodeKey: nodeKey ?? undefined, mode: "resume" });
      } catch {
        runStarted = false;
      }
      return { ...res, runStarted };
    },
    onSuccess: (data) => {
      toast.success(
        data.runStarted
          ? t("Перегенерация предмета {code} запущена", { code: itemCode(data.index) })
          : t("Картинка {code} сброшена — запусти шаг «Предметы» кнопкой ▶", {
              code: itemCode(data.index),
            }),
      );
      qc.invalidateQueries({ queryKey: ["project-assets", projectId, "items"] });
      qc.invalidateQueries({ queryKey: ["artifacts", projectId, "items"] });
      qc.invalidateQueries({ queryKey: ["project", projectId] });
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const uploadItem = useMutation({
    mutationFn: ({ file, index, path }: { file: File; index: number; path?: string | null }) =>
      api.replaceHeroImage(projectId, file, path ?? undefined, undefined, index),
    onSuccess: () => {
      toast.success(t("Референс предмета загружен"));
      qc.invalidateQueries({ queryKey: ["project-assets", projectId, "items"] });
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const deleteItem = useMutation({
    mutationFn: (index: number) => api.deleteItem(projectId, index),
    onSuccess: (data) => {
      toast.success(t("Предмет {code} удалён", { code: itemCode(data.index) }));
      setOpenCard(null);
      qc.invalidateQueries({ queryKey: ["project-assets", projectId, "items"] });
      qc.invalidateQueries({ queryKey: ["artifacts", projectId, "items"] });
      qc.invalidateQueries({ queryKey: ["project", projectId] });
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto pr-1 pb-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[11px] text-muted-foreground">
          {t("{done} из {total} готовы", {
            done: images.length,
            total: total || images.length,
          })}
        </span>
        <div className="ml-auto"><NodeSheetCheckPanel projectId={projectId} scope="items" /></div>
      </div>

      <div className="grid grid-cols-2 gap-3">
        {Array.from({ length: total }).map((_, i) => {
          const index = i + 1;
          const img = byIndex.get(index);
          const attrs = resolveItemAttrs(project.data, index, graph.data?.entities);
          return (
            <div key={`item-slot-${index}`} className="flex flex-col gap-1.5 rounded-xl border border-white/10 bg-black/25 p-2">
              <div
                className={cn(
                  "relative w-full overflow-hidden rounded-lg border bg-black/40",
                  img ? "border-white/10" : "border-dashed border-white/15",
                )}
                style={img ? undefined : { aspectRatio: "16 / 9" }}
              >
                {img ? <NodeCheckImageOverlay projectId={projectId} scope="items" code={`predmet${index}`} /> : null}
                {img ? (
                  <button
                    type="button"
                    className="block w-full cursor-pointer"
                    title={t("Открыть на весь экран")}
                    onClick={() => setZoom(img.previewUrl)}
                  >
                    <img src={img.previewUrl} alt="" className="block h-auto w-full object-contain" loading="lazy" />
                  </button>
                ) : (
                  <div className="flex h-full w-full flex-col items-center justify-center gap-1 select-none">
                    <span className="text-[13px] uppercase tracking-[0.22em] text-white/30">empty</span>
                    <span className="text-[10px] tracking-[0.12em] text-white/20">16:9</span>
                  </div>
                )}
                <span
                  className="pointer-events-none absolute right-1.5 top-1.5 z-[2] rounded bg-black/75 px-1.5 py-0.5 font-mono text-[10px] font-medium tracking-wide text-white/90 backdrop-blur-sm"
                  title={t("ID предмета")}
                >
                  {itemCode(index)}
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                <Button
                    size="sm"
                    variant="outline"
                    className="h-7 flex-1 gap-1.5 text-[11px]"
                    onClick={() => setOpenCard((cur) => (cur === i ? null : i))}
                  >
                    <ScrollText className="h-3.5 w-3.5" />
                    {t("Характеристики предмета")}
                  </Button>
                <button
                  type="button"
                  className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-white/15 text-white/60 hover:border-primary/60 hover:text-white disabled:opacity-50"
                  title={t("Перегенерировать этот предмет")}
                  disabled={regenItem.isPending}
                  onClick={() => regenItem.mutate(index)}
                >
                  {regenItem.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
                </button>
                <label
                  className="flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-md border border-white/15 text-white/60 hover:border-white/35 hover:text-white"
                  title={t("Загрузить референс предмета (картинку)")}
                >
                  {uploadItem.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
                  <input
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    className="hidden"
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) uploadItem.mutate({ file: f, index, path: img?.filePath ?? null });
                      e.target.value = "";
                    }}
                  />
                </label>
                {img?.downloadUrl ? (
                  <a
                    href={img.downloadUrl}
                    download
                    className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-white/15 text-white/50 hover:border-white/35 hover:text-white"
                    title={t("Скачать")}
                  >
                    <Download className="h-3.5 w-3.5" />
                  </a>
                ) : null}
                <button
                  type="button"
                  className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-rose-500/30 text-rose-300/80 hover:border-rose-400/60 hover:bg-rose-500/10 hover:text-rose-200"
                  title={t("Удалить предмет")}
                  disabled={deleteItem.isPending}
                  onClick={() => {
                    if (
                      !window.confirm(
                        t("Удалить предмет {code}? Картинка и описание тоже удалятся.", {
                          code: itemCode(index),
                        }),
                      )
                    )
                      return;
                    deleteItem.mutate(index);
                  }}
                >
                  {deleteItem.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Trash2 className="h-3.5 w-3.5" />}
                </button>
              </div>
              {openCard === i ? (
                <div className="mt-1">
                  <ItemDetailsCard
                    projectId={projectId}
                    index={index}
                    descriptions={descriptions}
                    attrs={attrs}
                    attrsMap={attrsMap}
                  />
                </div>
              ) : null}
            </div>
          );
        })}
        <button
          type="button"
          title={t("Добавить предмет")}
          disabled={addItem.isPending || project.isLoading}
          onClick={() => addItem.mutate()}
          className="group flex h-full min-h-[150px] flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed border-white/15 bg-black/20 transition-all duration-200 hover:border-primary/60 hover:bg-primary/5 hover:shadow-[0_0_28px_-8px_rgba(255,255,255,0.25)] disabled:cursor-not-allowed disabled:opacity-50"
        >
          {addItem.isPending ? (
            <Loader2 className="h-10 w-10 animate-spin text-white/50" />
          ) : (
            <Plus className="h-10 w-10 text-white/30 transition-transform duration-200 ease-out group-hover:scale-125 group-hover:text-white/75" />
          )}
          <span className="text-[11px] text-white/35 transition-colors group-hover:text-white/75">{t("Добавить предмет")}</span>
        </button>
      </div>

      {zoom
        ? createPortal(
            <div
              className="fixed inset-0 z-[300] flex items-center justify-center bg-black/90 p-4 backdrop-blur-sm"
              onClick={() => setZoom(null)}
            >
              <div
                className="relative flex max-h-[95vh] max-w-[95vw] flex-col items-center justify-center"
                onClick={(e) => e.stopPropagation()}
              >
                <img src={zoom} alt="" className="max-h-[88vh] max-w-[92vw] rounded-lg object-contain shadow-2xl" />
                <div className="absolute right-2 top-2 flex items-center gap-2">
                  <Button size="sm" variant="secondary" className="h-8 gap-1.5 text-xs" asChild>
                    <a href={zoom} target="_blank" rel="noreferrer">
                      <Maximize2 className="h-3.5 w-3.5" />
                      {t("В новой вкладке")}
                    </a>
                  </Button>
                  <Button size="icon" variant="secondary" className="h-8 w-8" onClick={() => setZoom(null)}>
                    ✕
                  </Button>
                </div>
              </div>
            </div>,
            document.body,
          )
        : null}
    </div>
  );
}

function FrameImagesView({
  projectId,
  nodeType,
  items,
  onHeroReplaced,
}: {
  projectId: number;
  nodeType: string;
  items: NodeResultItem[];
  onHeroReplaced?: () => void;
}) {
  const t = useT("canvas-results");
  const [index, setIndex] = useState(0);
  const [zoomOpen, setZoomOpen] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const qc = useQueryClient();
  const isHero = nodeType === "hero" || nodeType === "hitl_hero";
  const isItems = nodeType === "items";
  const current = items[index] ?? items[0];
  const graph = useQuery({ queryKey: ["db-graph", projectId], queryFn: () => api.dbGraph(projectId), enabled: isHero });
  const project = useQuery({ queryKey: ["project", projectId], queryFn: () => api.getProject(projectId), enabled: isHero });
  const characters = graph.data?.entities.filter(
    (entity) => entity.type === "character" && !entityIsArchived(entity),
  ) ?? [];
  const legacyDescriptions = project.data?.hero_descriptions ?? [];
  const addCharacter = useMutation({
    mutationFn: async () => {
      const used = new Set(characters.map((entity) => entity.code).filter(Boolean));
      let n = 1;
      while (used.has(`c${String(n).padStart(2, "0")}`)) n += 1;
      if (characters.length === 0 && legacyDescriptions.length > 0) {
        await api.patchProject(projectId, { hero_count: legacyDescriptions.length, hero_descriptions: [...legacyDescriptions, t("Персонаж {n}", { n: legacyDescriptions.length + 1 })] });
        return { legacy: true as const };
      }
      await api.dbAddEntity(projectId, { type: "character", code: `c${String(n).padStart(2, "0")}`, name: t("Персонаж {n}", { n }), attrs: { look: "", clothes: "", char: "", rules: "" } });
      return { legacy: false as const };
    },
    onSuccess: async (result) => {
      if (result.legacy) await qc.invalidateQueries({ queryKey: ["project", projectId] });
      else await qc.invalidateQueries({ queryKey: ["db-graph", projectId] });
      toast.success(t("Персонаж добавлен"));
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const replaceHero = useMutation({
    mutationFn: (file: File) =>
      api.replaceHeroImage(projectId, file, current?.filePath ?? undefined),
    onSuccess: () => {
      toast.success(t("Персонаж заменён"));
      qc.invalidateQueries({ queryKey: ["project-assets", projectId] });
      onHeroReplaced?.();
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto pr-1 pb-4">
      <div className="flex flex-wrap items-center gap-2">
        {isHero && (
          <Button size="sm" variant="outline" disabled={addCharacter.isPending || graph.isLoading} onClick={() => addCharacter.mutate()}>
            {addCharacter.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plus className="h-3.5 w-3.5" />}
            {t("Добавить персонажа")}
          </Button>
        )}
        {isHero && (
          <>
            <input
              ref={fileRef}
              type="file"
              accept="image/png,image/jpeg,image/webp"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) replaceHero.mutate(f);
                e.target.value = "";
              }}
            />
            <Button
              size="sm"
              variant="outline"
              disabled={replaceHero.isPending}
              onClick={() => fileRef.current?.click()}
            >
              {replaceHero.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Replace className="h-3.5 w-3.5" />
              )}
              {t("Заменить персонажа")}
            </Button>
          </>
        )}
        {current?.previewUrl && (
          <Button
            size="sm"
            variant="outline"
            onClick={() => setZoomOpen(true)}
          >
            <Maximize2 className="h-3.5 w-3.5" />
            {t("Открыть")}
          </Button>
        )}
        {current?.downloadUrl && (
          <Button size="sm" variant="outline" asChild>
            <a href={current.downloadUrl} download target="_blank" rel="noreferrer">
              <Download className="h-3.5 w-3.5" />
              {t("Скачать")}
            </a>
          </Button>
        )}
        {items.length > 1 && (
          <>
            <Button
              size="icon"
              variant="ghost"
              className="h-8 w-8"
              disabled={index <= 0}
              onClick={() => setIndex((i) => Math.max(0, i - 1))}
            >
              <ChevronLeft className="h-4 w-4" />
            </Button>
            <span className="text-[11px] text-muted-foreground">
              {index + 1} / {items.length}
            </span>
            <Button
              size="icon"
              variant="ghost"
              className="h-8 w-8"
              disabled={index >= items.length - 1}
              onClick={() => setIndex((i) => Math.min(items.length - 1, i + 1))}
            >
              <ChevronRight className="h-4 w-4" />
            </Button>
          </>
        )}
      </div>
      {items.length > 1 && (
        <div className="flex gap-2 overflow-x-auto pb-1">
          {items.map((item, i) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setIndex(i)}
              className={cn(
                "relative h-16 w-24 shrink-0 overflow-hidden rounded-lg border transition",
                i === index ? "border-primary ring-1 ring-primary/40 shadow-sm" : "border-white/10 hover:border-white/20",
              )}
            >
              {item.previewUrl ? (
                <img src={toThumbnailUrl(item.previewUrl)} alt="" className="h-full w-full object-cover" loading="lazy" />
              ) : (
                <span className="flex h-full items-center justify-center px-1 text-[9px]">{item.label}</span>
              )}
              <span className="absolute bottom-1 left-1 rounded bg-black/80 px-1.5 py-0.5 text-[9px] font-mono font-medium text-white backdrop-blur-sm">
                #{i + 1}
              </span>
            </button>
          ))}
        </div>
      )}
      {current?.previewUrl && (
        <div
          className="group relative flex justify-center rounded-xl border border-white/10 bg-black/30 p-2 cursor-pointer transition hover:border-white/25"
          onClick={() => setZoomOpen(true)}
          title={t("Нажмите, чтобы открыть на весь экран")}
        >
          <img src={current.previewUrl} alt="" className="max-h-[45vh] w-full object-contain transition group-hover:opacity-95" />
          {isHero && (characters[index]?.name || characters[index]?.code || legacyDescriptions[index]) ? <span className="absolute bottom-3 left-3 rounded bg-black/80 px-2 py-1 text-xs text-white">{characters[index]?.name || characters[index]?.code || legacyDescriptions[index]}</span> : null}
          <div className="absolute right-3 top-3 flex items-center gap-1.5 rounded-md bg-black/70 px-2.5 py-1 text-xs text-white/90 opacity-0 backdrop-blur-sm transition group-hover:opacity-100">
            <Maximize2 className="h-3.5 w-3.5" />
            {t("Увеличить")}
          </div>
        </div>
      )}
      {isHero ? (
        <section className="flex flex-col gap-2 rounded-md border border-white/10 bg-black/20 p-2">
          <h3 className="text-xs font-medium text-white/70">{t("Характеристики персонажей")}</h3>
          {characters.length > 0 ? characters.map((entity) => <HeroCharacterCard key={entity.id} projectId={projectId} entity={entity} />) : legacyDescriptions.map((name, i) => <LegacyHeroCharacterCard key={`legacy-${i}`} projectId={projectId} index={i} name={name} descriptions={legacyDescriptions} />)}
          {characters.length === 0 && legacyDescriptions.length === 0 ? <p className="text-xs text-muted-foreground">{t("Добавьте персонажа, чтобы заполнить его данные.")}</p> : null}
        </section>
      ) : null}
      {isItems ? (
        <div className="rounded-lg border border-white/10 bg-black/20 p-3">
          <p className="mb-1 text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
            {t("Описание предмета")}
          </p>
          <p className="max-h-36 overflow-auto whitespace-pre-wrap text-sm leading-relaxed text-foreground/90">
            {current?.content?.trim() || "—"}
          </p>
        </div>
      ) : !isHero ? (
        <div className="rounded-lg border border-white/10 bg-black/20 p-3">
          <p className="mb-1 text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
            {t("Закадровый текст")}
          </p>
          <p className="max-h-36 overflow-auto whitespace-pre-wrap text-sm leading-relaxed">
            {current?.content?.trim() || "—"}
          </p>
        </div>
      ) : null}

      {zoomOpen && current?.previewUrl && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/90 p-4 backdrop-blur-sm"
          onClick={() => setZoomOpen(false)}
        >
          <div
            className="relative flex max-h-[95vh] max-w-[95vw] flex-col items-center justify-center"
            onClick={(e) => e.stopPropagation()}
          >
            <img
              src={current.previewUrl}
              alt=""
              className="max-h-[88vh] max-w-[92vw] rounded-lg object-contain shadow-2xl"
            />
            <div className="absolute right-2 top-2 flex items-center gap-2">
              <Button size="sm" variant="secondary" className="h-8 gap-1.5 text-xs" asChild>
                <a href={current.previewUrl} target="_blank" rel="noreferrer">
                  <Maximize2 className="h-3.5 w-3.5" />
                  {t("В новой вкладке")}
                </a>
              </Button>
              {current.downloadUrl && (
                <Button size="sm" variant="secondary" className="h-8 gap-1.5 text-xs" asChild>
                  <a href={current.downloadUrl} download target="_blank" rel="noreferrer">
                    <Download className="h-3.5 w-3.5" />
                    {t("Скачать")}
                  </a>
                </Button>
              )}
              <Button
                size="icon"
                variant="secondary"
                className="h-8 w-8"
                onClick={() => setZoomOpen(false)}
              >
                ✕
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function FrameVideosView({ items }: { items: NodeResultItem[] }) {
  const t = useT("canvas-results");
  const [index, setIndex] = useState(0);
  const videoRef = useRef<HTMLVideoElement>(null);
  const current = items[index] ?? items[0];

  const goFullscreen = async () => {
    const el = videoRef.current;
    if (!el) return;
    try {
      if (el.requestFullscreen) await el.requestFullscreen();
    } catch {
      toast.error(t("Полноэкранный режим недоступен"));
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto pr-1 pb-4">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="outline" onClick={goFullscreen} disabled={!current?.previewUrl}>
          <Maximize2 className="h-3.5 w-3.5" />
          {t("На весь экран")}
        </Button>
        {current?.downloadUrl && (
          <Button size="sm" variant="outline" asChild>
            <a href={current.downloadUrl} download target="_blank" rel="noreferrer">
              <Download className="h-3.5 w-3.5" />
              {t("Скачать")}
            </a>
          </Button>
        )}
        {items.length > 1 && (
          <>
            <Button
              size="icon"
              variant="ghost"
              className="h-8 w-8"
              disabled={index <= 0}
              onClick={() => setIndex((i) => Math.max(0, i - 1))}
            >
              <ChevronLeft className="h-4 w-4" />
            </Button>
            <span className="text-[11px] text-muted-foreground">
              {index + 1} / {items.length}
            </span>
            <Button
              size="icon"
              variant="ghost"
              className="h-8 w-8"
              disabled={index >= items.length - 1}
              onClick={() => setIndex((i) => Math.min(items.length - 1, i + 1))}
            >
              <ChevronRight className="h-4 w-4" />
            </Button>
          </>
        )}
      </div>
      <div className="flex flex-1 items-center justify-center rounded-xl border border-white/10 bg-black/40 p-2">
        {current?.previewUrl ? (
          <video
            ref={videoRef}
            src={current.previewUrl}
            controls
            className="max-h-[60vh] w-full object-contain"
          />
        ) : (
          <p className="py-12 text-sm text-muted-foreground">{t("Видео ещё не сгенерировано")}</p>
        )}
      </div>
    </div>
  );
}

function shotFrameCheckCode(frame: MediaFrameItem): string {
  const number = String(frame.number ?? "").trim() || String(frame.frame_id ?? "");
  const label = String(frame.label ?? "").trim();
  // Ключ проверки кадра — `frame:<номер>-<shot_id>` из артефакта
  // (`frame:7-S7-K2`). Раньше здесь собирался `frame:7-s2`, из-за чего
  // кнопка истории открывала чужую/пустую единицу.
  if (/^S\d+-K\d+(?:-END)?$/i.test(label)) return `${number}-${label}`;
  const shot = label.match(/^K(\d+)$/i)?.[1];
  return shot && Number(shot) > 1 ? `${number}-s${shot}` : number;
}

function mediaFrameKey(frame: MediaFrameItem): string {
  return `${frame.frame_id}:${frame.label ?? frame.number}`;
}

function SceneImagesGalleryView({ projectId }: { projectId: number }) {
  const t = useT("canvas-results");
  const qc = useQueryClient();
  const media = useQuery({
    queryKey: ["media-review", projectId, "images"],
    queryFn: () => api.listMediaReview(projectId, "images"),
    refetchInterval: 5000,
  });
  const [zoom, setZoom] = useState<MediaFrameItem | null>(null);
  const [promptKey, setPromptKey] = useState<string | null>(null);
  const [promptDraft, setPromptDraft] = useState("");

  const items = (media.data ?? []).filter((f) => f.preview_url);
  const promptItem = promptKey ? items.find((frame) => mediaFrameKey(frame) === promptKey) : null;
  const promptText = promptDraft;

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ["media-review", projectId, "images"] });
    void qc.invalidateQueries({ queryKey: ["project-assets", projectId] });
    void qc.invalidateQueries({ queryKey: ["project", projectId] });
  };

  const regenerateShot = useMutation({
    mutationFn: (frame: MediaFrameItem) =>
      api.regenMontageShotImage(projectId, frame.number, frame.label ?? ""),
    onMutate: (frame) => {
      toast.loading(t("Перерисовываю {label}…", { label: frame.label ?? `#${frame.number}` }), {
        id: `shot-regen-${mediaFrameKey(frame)}`,
      });
    },
    onSuccess: (_data, frame) => {
      toast.success(t("Картинка {label} перерисована", { label: frame.label ?? `#${frame.number}` }), {
        id: `shot-regen-${mediaFrameKey(frame)}`,
      });
      invalidate();
    },
    onError: (e, frame) => {
      toast.error(errorMessageFromUnknown(e), {
        id: `shot-regen-${mediaFrameKey(frame)}`,
      });
    },
  });

  const uploadShot = useMutation({
    mutationFn: ({ frame, file }: { frame: MediaFrameItem; file: File }) =>
      api.uploadMontageShotImage(projectId, frame.number, frame.label ?? "", file),
    onSuccess: (_data, variables) => {
      toast.success(
        t("Картинка {label} загружена", {
          label: variables.frame.label ?? `#${variables.frame.number}`,
        }),
      );
      invalidate();
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const deleteShot = useMutation({
    mutationFn: (frame: MediaFrameItem) =>
      api.deleteMontageShotImage(projectId, frame.number, frame.label ?? ""),
    onSuccess: (_data, frame) => {
      toast.success(t("Картинка {label} удалена", { label: frame.label ?? `#${frame.number}` }));
      invalidate();
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const savePrompt = useMutation({
    mutationFn: ({ frame, prompt }: { frame: MediaFrameItem; prompt: string }) =>
      api.saveMontageShotPrompt(projectId, frame.number, frame.label ?? "", prompt),
    onSuccess: () => {
      toast.success(t("Промт кадра сохранён"));
      invalidate();
      setPromptKey(null);
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const saveAndRegenerate = async () => {
    if (!promptItem) return;
    try {
      await savePrompt.mutateAsync({ frame: promptItem, prompt: promptText });
      await regenerateShot.mutateAsync(promptItem);
    } catch {
      // ошибки сохранения/перерисовки уже показаны тостами mutation-хуков
    }
  };

  if (media.isLoading) return <LoadingBlock />;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto pr-1 pb-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[11px] text-muted-foreground">{t("{n} изображений", { n: items.length })}</span>
        {regenerateShot.isPending && regenerateShot.variables ? (
          <span className="inline-flex items-center gap-1.5 text-[11px] text-amber-200">
            <Loader2 className="h-3 w-3 animate-spin" />
            {t("Перерисовываю {label}…", { label: regenerateShot.variables.label ?? `#${regenerateShot.variables.number}` })}
          </span>
        ) : null}
        <div className="ml-auto"><NodeSheetCheckPanel projectId={projectId} scope="frames" /></div>
      </div>

      <div className="grid grid-cols-2 gap-3">
        {items.map((frame) => {
          const key = mediaFrameKey(frame);
          const shotId = String(frame.label ?? "").trim();
          const shotReady = /^S\d+-K\d+(?:-END)?$/i.test(shotId);
          const busy =
            regenerateShot.isPending ||
            uploadShot.isPending ||
            deleteShot.isPending;
          const regenTarget =
            regenerateShot.isPending && regenerateShot.variables
              ? mediaFrameKey(regenerateShot.variables)
              : null;
          const uploadTarget =
            uploadShot.isPending && uploadShot.variables
              ? mediaFrameKey(uploadShot.variables.frame)
              : null;
          const deleteTarget =
            deleteShot.isPending && deleteShot.variables
              ? mediaFrameKey(deleteShot.variables)
              : null;
          const isRegenerating = regenTarget === key;
          const isUploading = uploadTarget === key;
          const isDeleting = deleteTarget === key;
          const label = frame.label ?? `#${frame.number}`;
          return (
            <div key={key} className="flex flex-col gap-1.5 rounded-xl border border-white/10 bg-black/25 p-2">
              <div className="relative w-full overflow-hidden rounded-lg border border-white/10 bg-black/40">
                <NodeCheckImageOverlay
                  projectId={projectId}
                  scope="frames"
                  code={shotFrameCheckCode(frame)}
                />
                <button
                  type="button"
                  className="block w-full cursor-pointer"
                  title={t("Открыть на весь экран")}
                  onClick={() => setZoom(frame)}
                >
                  <img
                    src={frame.preview_url ?? undefined}
                    alt={t("Кадр {label}", { label })}
                    className="block h-auto w-full object-contain"
                    loading="lazy"
                  />
                </button>
                <span
                  className="pointer-events-none absolute right-1.5 top-1.5 z-[2] rounded bg-black/75 px-1.5 py-0.5 font-mono text-[10px] text-white/90 backdrop-blur-sm"
                  title={t("Код кадра")}
                >
                  {label}
                </span>
                {isRegenerating ? (
                  <div className="pointer-events-none absolute inset-0 z-[4] flex items-center justify-center bg-black/70 backdrop-blur-[1px]">
                    <span className="inline-flex items-center gap-2 rounded-lg border border-white/15 bg-black/70 px-3 py-1.5 text-[11px] text-white">
                      <Loader2 className="h-4 w-4 animate-spin" />
                      {t("Перерисовываю…")}
                    </span>
                  </div>
                ) : null}
              </div>
              <div className="flex items-center gap-1.5">
                <Button
                  size="sm"
                  variant="outline"
                  className="h-7 flex-1 gap-1.5 text-[11px]"
                  onClick={() => {
                    setPromptKey(key);
                    setPromptDraft(frame.image_prompt ?? "");
                  }}
                >
                  <ScrollText className="h-3.5 w-3.5" />
                  {t("Промт кадра")}
                </Button>
                <button
                  type="button"
                  className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-white/15 text-white/60 hover:border-primary/60 hover:text-white disabled:opacity-50"
                  title={t("Перерисовать этот кадр")}
                  disabled={!shotReady || busy}
                  onClick={() => regenerateShot.mutate(frame)}
                >
                  {isRegenerating ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <RefreshCw className="h-3.5 w-3.5" />
                  )}
                </button>
                <label
                  className={cn(
                    "flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-md border border-white/15 text-white/60 hover:border-white/35 hover:text-white",
                    (!shotReady || busy) && "pointer-events-none opacity-50",
                  )}
                  title={t("Загрузить картинку кадра")}
                >
                  {isUploading ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Upload className="h-3.5 w-3.5" />
                  )}
                  <input
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    className="hidden"
                    disabled={!shotReady || busy}
                    onChange={(e) => {
                      const file = e.target.files?.[0];
                      if (file) uploadShot.mutate({ frame, file });
                      e.target.value = "";
                    }}
                  />
                </label>
                {frame.preview_url ? (
                  <a
                    href={frame.preview_url}
                    download
                    className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-white/15 text-white/50 hover:border-white/35 hover:text-white"
                    title={t("Скачать")}
                  >
                    <Download className="h-3.5 w-3.5" />
                  </a>
                ) : null}
                <button
                  type="button"
                  className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-rose-500/30 text-rose-300/80 hover:border-rose-400/60 hover:bg-rose-500/10 hover:text-rose-200 disabled:opacity-50"
                  title={t("Удалить картинку кадра")}
                  disabled={!shotReady || busy}
                  onClick={() => {
                    if (!window.confirm(t("Удалить картинку {label}?", { label }))) return;
                    deleteShot.mutate(frame);
                  }}
                >
                  {isDeleting ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Trash2 className="h-3.5 w-3.5" />
                  )}
                </button>
              </div>
            </div>
          );
        })}
      </div>

      {promptKey && promptItem ? createPortal(
        <div
          role="dialog"
          aria-modal="true"
          aria-label={t("Промт кадра")}
          className="pointer-events-auto fixed inset-0 z-[300] flex items-center justify-center bg-black/85 p-4 backdrop-blur-sm"
          onClick={() => setPromptKey(null)}
        >
          <div
            className="flex max-h-[88vh] w-[min(760px,94vw)] flex-col gap-3 overflow-y-auto rounded-xl border border-white/10 bg-[#0c0c0e] p-4 text-white"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-3">
              <h4 className="text-[15px] font-semibold">
                {t("Промт кадра {label}", { label: promptItem.label ?? `#${promptItem.number}` })}
              </h4>
              <Button size="icon" variant="secondary" className="h-8 w-8" onClick={() => setPromptKey(null)}>
                ✕
              </Button>
            </div>
            <div className="text-[11.5px] text-white/50">{t("символов: {n}", { n: promptText.length })}</div>
            <Textarea
              className="nowheel min-h-[260px] font-mono text-[12px] leading-snug"
              value={promptText}
              onChange={(e) => setPromptDraft(e.target.value)}
              spellCheck={false}
            />
            {!promptText ? (
              <p className="text-[13px] text-white/50">{t("Промт не сохранён.")}</p>
            ) : null}
            <p className="text-[11px] text-white/45">
              {t("«Сохранить и перерисовать» сохранит правку и сразу перерисует этот кадр. Или сохрани и закрой окно, затем нажми «Перерисовать этот кадр».")}
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                variant="default"
                className="h-8 gap-1.5 text-xs"
                disabled={!promptText.trim() || savePrompt.isPending || regenerateShot.isPending}
                onClick={() => void saveAndRegenerate()}
              >
                {savePrompt.isPending || regenerateShot.isPending ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <RefreshCw className="h-3.5 w-3.5" />
                )}
                {t("Сохранить и перерисовать")}
              </Button>
              <Button
                size="sm"
                variant="outline"
                className="h-8 gap-1.5 text-xs"
                disabled={savePrompt.isPending || regenerateShot.isPending || !promptText.trim()}
                onClick={() => {
                  if (!promptItem) return;
                  savePrompt.mutate({ frame: promptItem, prompt: promptText });
                }}
              >
                {savePrompt.isPending ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Save className="h-3.5 w-3.5" />
                )}
                {t("Сохранить промт")}
              </Button>
              <Button
                size="sm"
                variant="outline"
                className="h-8 gap-1.5 text-xs"
                disabled={!promptText}
                onClick={() => {
                  void navigator.clipboard.writeText(promptText).then(
                    () => toast.success(t("Промт скопирован")),
                    (error) => toast.error(errorMessageFromUnknown(error)),
                  );
                }}
              >
                <Copy className="h-3.5 w-3.5" />
                {t("Копировать")}
              </Button>
            </div>
          </div>
        </div>, document.body,
      ) : null}

      {zoom ? createPortal(
        <div
          role="dialog"
          aria-modal="true"
          aria-label={t("Просмотр изображения")}
          className="pointer-events-auto fixed inset-0 z-[300] flex items-center justify-center bg-black/90 p-4 backdrop-blur-sm"
          onClick={() => setZoom(null)}
        >
          <div
            className="relative flex max-h-[95vh] max-w-[95vw] flex-col items-center justify-center"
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
            <div className="absolute right-2 top-2 flex items-center gap-2">
              <Button size="sm" variant="secondary" className="h-8 gap-1.5 text-xs" asChild>
                <a href={zoom.preview_url ?? ""} target="_blank" rel="noreferrer">
                  <Maximize2 className="h-3.5 w-3.5" />
                  {t("В новой вкладке")}
                </a>
              </Button>
              <Button size="icon" variant="secondary" className="h-8 w-8" onClick={() => setZoom(null)}>
                ✕
              </Button>
            </div>
          </div>
        </div>, document.body,
      ) : null}
    </div>
  );
}

function SceneVideosGalleryView({ projectId }: { projectId: number }) {
  const media = useQuery({
    queryKey: ["media-review", projectId, "videos"],
    queryFn: () => api.listMediaReview(projectId, "videos"),
    refetchInterval: 5000,
  });

  if (media.isLoading) return <LoadingBlock />;

  const items = (media.data ?? []).filter((f) => f.preview_url);

  return (
    <div className="min-h-0 flex-1 overflow-y-auto pr-1 pb-4">
      <MediaFrameGallery
        projectId={projectId}
        kind="videos"
        items={items}
        showApproveButtons={false}
      />
    </div>
  );
}

function TopicEditView({
  projectId,
  snapshot,
}: {
  projectId: number;
  snapshot: NodeResultSnapshot;
}) {
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto p-1 pb-4">
      <TopicEditor
        projectId={projectId}
        initialTopic={snapshot.items[0]?.content ?? ""}
      />
    </div>
  );
}

function ShotsReportView({ snapshot }: { snapshot: NodeResultSnapshot }) {
  const t = useT("canvas-results");
  const url =
    snapshot.items.find((i) => i.previewUrl || i.downloadUrl)?.previewUrl ||
    snapshot.items.find((i) => i.downloadUrl)?.downloadUrl ||
    "";
  if (!url) {
    return (
      <p className="text-sm text-muted-foreground">
        {t("Отчёт ещё не собран. Запусти ноду «Отчёт: кадры + промты».")}
      </p>
    );
  }
  return (
    <div className="min-h-0 flex-1 overflow-auto bg-black">
      <iframe
        title={t("Отчёт кадров")}
        src={url}
        sandbox="allow-scripts"
        className="block h-full min-h-[70vh] w-full border-0 bg-black"
      />
    </div>
  );
}

export function ShotPromptResultsView({ projectId }: { projectId: number }) {
  const t = useT("canvas-results");
  const frames = useQuery({
    queryKey: ["frames", projectId],
    queryFn: () => api.listFrames(projectId),
    refetchInterval: 5000,
  });
  const items = useMemo(() => shotPromptResults(frames.data ?? []), [frames.data]);
  const copy = (value: string) => {
    void navigator.clipboard.writeText(value).then(
      () => toast.success(t("Промт скопирован")),
      (error) => toast.error(errorMessageFromUnknown(error)),
    );
  };
  if (frames.isLoading) return <LoadingBlock />;
  if (frames.isError) return <p role="alert" className="text-sm text-rose-300">{errorMessageFromUnknown(frames.error)}</p>;
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto pr-1 pb-4" data-shot-prompt-results>
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/10 pb-2">
        <span className="text-xs text-muted-foreground">
          {t("Шотов: {n} · с промтами: {m}", {
            n: items.length,
            m: items.filter((item) => item.start || item.end).length,
          })}
        </span>
        <Button
          size="sm"
          variant="outline"
          disabled={!items.some((item) => item.start || item.end)}
          onClick={() =>
            copy(
              items
                .map(
                  (item) =>
                    `${t("Сцена {scene} · {id}", { scene: item.scene, id: item.id })}\n${t("Старт:")}\n${item.start}${item.end ? `\n${t("Конец:")}\n${item.end}` : ""}`,
                )
                .join("\n\n"),
            )
          }
        >
          <Copy className="h-3.5 w-3.5" />{t("Копировать всё")}
        </Button>
      </div>
      {items.length === 0 ? <p className="text-sm text-muted-foreground">{t("Шоты ещё не сохранены. Запустите шаг подготовки шотов.")}</p> : null}
      {items.map((item) => (
        <article key={item.key} data-shot-prompt-id={item.id} className="rounded-xl border border-white/10 bg-black/25 p-3">
          <h3 className="mb-3 text-sm font-medium">{t("Сцена {scene}", { scene: item.scene })} · <span className="font-mono">{item.id}</span></h3>
          {([["start", "Старт", item.start], ["end", "Конец", item.end]] as const).map(([key, label, prompt]) => (
            <section key={key} className="mb-3 last:mb-0">
              <div className="mb-2 flex items-center justify-between gap-2">
                <span className="text-xs text-muted-foreground">{t(label)} · {t("{n} симв.", { n: prompt.length })}</span>
                <Button size="sm" variant="outline" className="h-7 text-xs" disabled={!prompt} aria-label={t("Копировать {label} {id}", { label: t(label).toLowerCase(), id: item.id })} onClick={() => copy(prompt)}><Copy className="h-3 w-3" />{t("Копировать")}</Button>
              </div>
              <pre className="whitespace-pre-wrap break-words rounded-lg bg-black/40 p-3 font-mono text-xs leading-relaxed select-text">{prompt || (key === "end" ? t("Отдельный промт конца не требуется / не сохранён.") : t("Промт ещё не сохранён."))}</pre>
            </section>
          ))}
        </article>
      ))}
    </div>
  );
}

function ExcelGptResultView({
  projectId,
  nodeKey,
  nodeType,
  snapshot,
}: {
  projectId: number;
  nodeKey?: string | null;
  nodeType?: string | null;
  snapshot: NodeResultSnapshot;
}) {
  if (/_pk_prompts(?:_v2)?$/.test(nodeKey ?? "")) {
    return <ShotPromptResultsView projectId={projectId} />;
  }
  const xlsxItem = snapshot.items.find((i) => i.kind === "xlsx");

  return (
    <div className="space-y-3 overflow-y-auto pr-1 pb-4">
      <XlsxUploadBar
        projectId={projectId}
        nodeKey={nodeKey}
        nodeType={nodeType}
      />
      {xlsxItem ? (
        <p className="text-xs text-muted-foreground">{snapshot.summary}</p>
      ) : null}
    </div>
  );
}

function DefaultResultView({
  projectId,
  nodeKey,
  snapshot,
}: {
  projectId: number;
  nodeKey?: string | null;
  snapshot: NodeResultSnapshot;
}) {
  const t = useT("canvas-results");
  const fileRef = useRef<HTMLInputElement>(null);
  const qc = useQueryClient();
  const uploadXlsx = useMutation({
    mutationFn: (file: File) =>
      api.uploadProjectXlsx(projectId, file, {
        nodeKey: nodeKey ?? undefined,
      }),
    onSuccess: () => {
      toast.success(t("Excel заменён"));
      qc.invalidateQueries({ queryKey: ["project", projectId] });
      qc.invalidateQueries({ queryKey: ["xlsx-preview", projectId] });
      qc.invalidateQueries({ queryKey: ["xlsx-sheets", projectId] });
      qc.invalidateQueries({ queryKey: ["v-menu-xlsx-preview", projectId] });
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const item = snapshot.items[0];
  if (!item) {
    return <p className="text-sm text-muted-foreground">{t("Нет данных для отображения.")}</p>;
  }

  return (
    <div className="space-y-3 overflow-y-auto pr-1 pb-4">
      {item.kind === "xlsx" && (
        <div className="flex gap-2">
          <Button size="sm" variant="outline" onClick={() => fileRef.current?.click()} className="h-8 gap-1.5 text-xs text-zinc-300 hover:text-white border-white/10 hover:bg-zinc-800">
            <Upload className="h-3.5 w-3.5" />
            {t("Загрузить файл")}
          </Button>
          <input
            ref={fileRef}
            type="file"
            accept=".xlsx,.xls"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) uploadXlsx.mutate(f);
              e.target.value = "";
            }}
          />
        </div>
      )}
      {item.previewUrl && item.kind === "image" && (
        <img src={item.previewUrl} alt="" className="max-h-64 rounded-lg object-contain" />
      )}
      {item.previewUrl && item.kind === "video" && (
        <div className="space-y-2">
          <video
            src={item.previewUrl}
            controls
            className="max-h-[60vh] w-full rounded-lg bg-black object-contain"
          />
          {item.downloadUrl ? (
            <Button size="sm" variant="outline" asChild>
              <a href={item.downloadUrl} download>
                <Download className="h-3.5 w-3.5" />
                {t("Скачать")}
              </a>
            </Button>
          ) : null}
        </div>
      )}
      {item.previewUrl && item.kind === "audio" && (
        <ResultAudioCard
          src={item.previewUrl}
          label={item.label}
          downloadUrl={item.downloadUrl}
        />
      )}
      {item.kind === "file" && (
        <div className="flex items-center justify-between rounded-xl border border-white/10 bg-white/[0.02] p-4">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-white/5 border border-white/10">
              <FileText className="h-4 w-4 text-primary" />
            </div>
            <div>
              <p className="text-sm font-medium text-foreground">{item.label}</p>
              <p className="text-xs text-muted-foreground">{t("Файл результатов готов")}</p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            {(item.previewUrl || item.downloadUrl) && (
              <Button size="sm" variant="outline" asChild>
                <a
                  href={item.previewUrl || item.downloadUrl || "#"}
                  target="_blank"
                  rel="noreferrer"
                >
                  {t("Открыть отчёт")}
                </a>
              </Button>
            )}
            {item.downloadUrl && (
              <Button size="sm" variant="outline" asChild>
                <a href={item.downloadUrl} download>
                  <Download className="h-3.5 w-3.5" />
                  {t("Скачать")}
                </a>
              </Button>
            )}
          </div>
        </div>
      )}
      {item.content && (
        <pre className="max-h-[480px] overflow-auto whitespace-pre-wrap rounded-lg bg-black/40 p-3.5 text-xs select-text [scrollbar-gutter:stable] [scrollbar-width:thin] [scrollbar-color:hsl(0_0%_55%_/_0.55)_transparent] [&::-webkit-scrollbar]:w-2 [&::-webkit-scrollbar]:h-2 [&::-webkit-scrollbar-thumb]:rounded-full [&::-webkit-scrollbar-thumb]:bg-white/25 [&::-webkit-scrollbar-thumb:hover]:bg-white/45 [&::-webkit-scrollbar-track]:bg-transparent">
          {item.content}
        </pre>
      )}
    </div>
  );
}

function SfxPlanView({
  projectId,
  snapshot,
}: {
  projectId: number;
  snapshot: NodeResultSnapshot;
}) {
  const t = useT("canvas-results");
  const [copied, setCopied] = useState(false);
  const project = useQuery({
    queryKey: ["project", projectId],
    queryFn: () => api.getProject(projectId),
  });

  if (project.isLoading) return <LoadingBlock />;

  const meta = (project.data?.meta || {}) as Record<string, unknown>;
  const aiJobs = (meta.ai_jobs || {}) as Record<string, unknown>;
  const rawPlan = (aiJobs.sfx_plan || meta.sfx_plan) as
    | {
        total_duration?: number;
        events?: Array<{
          frame_number: number;
          t_start: number;
          duration: number;
          kind: string;
          prompt: string;
          gain: number;
          duck: boolean;
        }>;
      }
    | undefined;

  const events = rawPlan?.events || [];
  const totalDuration = rawPlan?.total_duration;

  const kindColors: Record<string, { bg: string; text: string; border: string }> = {
    hit: { bg: "bg-rose-500/15", text: "text-rose-300", border: "border-rose-500/30" },
    whoosh: { bg: "bg-cyan-500/15", text: "text-cyan-300", border: "border-cyan-500/30" },
    foley: { bg: "bg-emerald-500/15", text: "text-emerald-300", border: "border-emerald-500/30" },
    stinger: { bg: "bg-purple-500/15", text: "text-purple-300", border: "border-purple-500/30" },
    riser: { bg: "bg-amber-500/15", text: "text-amber-300", border: "border-amber-500/30" },
    ambience: { bg: "bg-indigo-500/15", text: "text-indigo-300", border: "border-indigo-500/30" },
    transition: { bg: "bg-sky-500/15", text: "text-sky-300", border: "border-sky-500/30" },
  };

  const copyJson = () => {
    if (!rawPlan) return;
    navigator.clipboard.writeText(JSON.stringify(rawPlan, null, 2));
    setCopied(true);
    toast.success(t("План звуков скопирован в буфер"));
    setTimeout(() => setCopied(false), 2000);
  };

  if (!events.length) {
    return (
      <div className="flex flex-col items-center justify-center gap-3 rounded-2xl border border-white/10 bg-white/[0.02] p-8 text-center">
        <Volume2 className="h-8 w-8 text-muted-foreground/60" />
        <div>
          <p className="text-sm font-medium text-foreground">{t("План звуков ещё не составлен")}</p>
          <p className="mt-1 text-xs text-muted-foreground">
            {t("Запустите шаг «План звуков», чтобы ИИ-агент расставил эффекты по таймлайну.")}
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto p-1 pb-4">
      {/* Сводная карточка */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-white/10 bg-gradient-to-r from-amber-500/5 via-violet-500/5 to-transparent p-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-amber-500/15 text-amber-300 border border-amber-500/30">
            <Volume2 className="h-5 w-5" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <span className="text-sm font-semibold text-foreground">{t("План звуков (SFX)")}</span>
              <span className="rounded-md bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-300 border border-emerald-500/30">
                {t("Готов · {n} событий", { n: events.length })}
              </span>
            </div>
            <p className="text-xs text-muted-foreground mt-0.5">
              {t("Хронометраж:")} {totalDuration ? t("{n} с", { n: totalDuration }) : "—"} · {t("Подготовлено для шага «Звуки (SFX)»")}
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Button size="sm" variant="outline" className="h-8 gap-1.5 text-xs" onClick={copyJson}>
            {copied ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
            {copied ? t("Скопировано") : t("Копировать JSON")}
          </Button>
          {snapshot.items[0]?.downloadUrl ? (
            <Button size="sm" variant="outline" className="h-8 gap-1.5 text-xs" asChild>
              <a href={snapshot.items[0].downloadUrl} download>
                <Download className="h-3.5 w-3.5" />
                {t("Скачать")}
              </a>
            </Button>
          ) : null}
        </div>
      </div>

      {/* Список звуковых событий */}
      <div className="flex flex-col gap-2">
        {events.map((ev, idx) => {
          const style = kindColors[ev.kind.toLowerCase()] || {
            bg: "bg-white/5",
            text: "text-zinc-300",
            border: "border-white/10",
          };
          return (
            <div
              key={idx}
              className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-xl border border-white/10 bg-white/[0.02] hover:bg-white/[0.04] p-3.5 transition-colors"
            >
              <div className="flex items-start sm:items-center gap-3">
                <span className="text-xs font-mono text-muted-foreground w-6 shrink-0">
                  #{idx + 1}
                </span>
                <div className="flex flex-wrap items-center gap-2">
                  <span
                    className={cn(
                      "rounded-lg px-2.5 py-1 text-xs font-semibold uppercase tracking-wider border",
                      style.bg,
                      style.text,
                      style.border,
                    )}
                  >
                    {ev.kind}
                  </span>
                  <span className="rounded-md bg-white/5 px-2 py-0.5 text-xs font-mono text-zinc-300 border border-white/10">
                    {t("{start} с (+{dur} с)", { start: ev.t_start.toFixed(1), dur: ev.duration.toFixed(1) })}
                  </span>
                  <span className="rounded-md bg-white/5 px-2 py-0.5 text-xs text-zinc-400 border border-white/10">
                    {t("Кадр {n}", { n: ev.frame_number })}
                  </span>
                  {ev.duck && (
                    <span className="rounded-md bg-blue-500/10 px-2 py-0.5 text-[11px] text-blue-300 border border-blue-500/20">
                      {t("Duck (под голосом)")}
                    </span>
                  )}
                </div>
              </div>
              <div className="flex items-center justify-between sm:justify-end gap-3 min-w-0 flex-1 sm:max-w-[55%]">
                <p className="text-xs text-zinc-200 truncate font-sans" title={ev.prompt}>
                  «{ev.prompt}»
                </p>
                <span className="shrink-0 text-[11px] font-mono text-muted-foreground">
                  {Math.round(ev.gain * 100)}%
                </span>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function SfxGenView({
  projectId,
  snapshot,
}: {
  projectId: number;
  snapshot: NodeResultSnapshot;
}) {
  const t = useT("canvas-results");
  const project = useQuery({
    queryKey: ["project", projectId],
    queryFn: () => api.getProject(projectId),
  });

  if (project.isLoading) return <LoadingBlock />;

  const meta = (project.data?.meta || {}) as Record<string, unknown>;
  const aiJobs = (meta.ai_jobs || {}) as Record<string, unknown>;
  const sfxPlan = (aiJobs.sfx_plan || meta.sfx_plan) as
    | {
        total_duration?: number;
        events?: Array<{
          frame_number: number;
          t_start: number;
          duration: number;
          kind: string;
          prompt: string;
          gain: number;
          duck: boolean;
        }>;
      }
    | undefined;

  const sfxFilesRecord = aiJobs.sfx_files as
    | {
        files?: Array<{
          idx: number;
          path: string;
          frame_number: number;
          t_start: number;
          duration: number;
          kind: string;
          gain: number;
          duck: boolean;
          provider: string;
          prompt?: string;
        }>;
      }
    | undefined;

  const plannedEvents = sfxPlan?.events || [];
  const generatedFiles = sfxFilesRecord?.files || [];
  const items = snapshot.items;
  const hasFiles = generatedFiles.length > 0 || items.length > 0;

  const kindColors: Record<string, { bg: string; text: string; border: string }> = {
    hit: { bg: "bg-rose-500/15", text: "text-rose-300", border: "border-rose-500/30" },
    whoosh: { bg: "bg-cyan-500/15", text: "text-cyan-300", border: "border-cyan-500/30" },
    foley: { bg: "bg-emerald-500/15", text: "text-emerald-300", border: "border-emerald-500/30" },
    stinger: { bg: "bg-purple-500/15", text: "text-purple-300", border: "border-purple-500/30" },
    riser: { bg: "bg-amber-500/15", text: "text-amber-300", border: "border-amber-500/30" },
    ambience: { bg: "bg-indigo-500/15", text: "text-indigo-300", border: "border-indigo-500/30" },
    transition: { bg: "bg-sky-500/15", text: "text-sky-300", border: "border-sky-500/30" },
  };

  if (!hasFiles) {
    return (
      <div className="flex flex-col gap-4">
        <div className="flex flex-col items-center justify-center gap-3 rounded-2xl border border-white/10 bg-white/[0.02] p-8 text-center">
          <Volume2 className="h-8 w-8 text-muted-foreground/60" />
          <div>
            <p className="text-sm font-medium text-foreground">{t("Звуки ещё не сгенерированы")}</p>
            <p className="mt-1 text-xs text-muted-foreground max-w-md">
              {plannedEvents.length > 0
                ? t("В плане подготовлено {n} звуковых событий. Нажмите «Запустить шаг», чтобы синтезировать звуки через ElevenLabs API / локальный синтезатор.", { n: plannedEvents.length })
                : t("Сначала запустите шаг «План звуков», чтобы разметить звуковые эффекты по таймлайну.")}
            </p>
          </div>
        </div>

        {plannedEvents.length > 0 && (
          <div className="flex flex-col gap-2 opacity-60">
            <div className="text-xs font-semibold text-zinc-400 px-1">
              {t("Очередь генерации по плану ({n} событий):", { n: plannedEvents.length })}
            </div>
            {plannedEvents.map((ev, idx) => {
              const style = kindColors[ev.kind.toLowerCase()] || {
                bg: "bg-white/5",
                text: "text-zinc-300",
                border: "border-white/10",
              };
              return (
                <div
                  key={idx}
                  className="flex items-center justify-between gap-3 rounded-xl border border-white/5 bg-white/[0.01] p-3 text-xs"
                >
                  <div className="flex items-center gap-2.5">
                    <span className="font-mono text-zinc-500">#{idx + 1}</span>
                    <span
                      className={cn(
                        "rounded px-2 py-0.5 text-[11px] font-semibold uppercase border",
                        style.bg,
                        style.text,
                        style.border,
                      )}
                    >
                      {ev.kind}
                    </span>
                    <span className="text-zinc-400 font-mono">
                      {t("{start} с · Кадр {frame}", { start: ev.t_start.toFixed(1), frame: ev.frame_number })}
                    </span>
                  </div>
                  <span className="text-zinc-400 truncate max-w-[50%]">«{ev.prompt}»</span>
                </div>
              );
            })}
          </div>
        )}
      </div>
    );
  }

  const displayItems = generatedFiles.length > 0
    ? generatedFiles.map((file, idx) => {
        const planEv = plannedEvents[file.idx ?? idx];
        const prompt = file.prompt || planEv?.prompt || "";
        const url = `/api/files?path=${encodeURIComponent(file.path)}`;
        return {
          idx: file.idx ?? idx,
          kind: file.kind,
          provider: file.provider,
          tStart: file.t_start,
          duration: file.duration,
          frameNumber: file.frame_number,
          gain: file.gain,
          duck: file.duck,
          prompt,
          audioUrl: url,
          fileName: file.path.split(/[/\\]/).pop() || `sfx_${idx}.mp3`,
        };
      })
    : items.map((item, idx) => {
        const planEv = plannedEvents[idx];
        const rawKind = item.label?.split("_")[2]?.replace(/\.\w+$/, "") || planEv?.kind || "sfx";
        return {
          idx,
          kind: rawKind,
          provider: "elevenlabs",
          tStart: planEv?.t_start ?? 0,
          duration: planEv?.duration ?? 0,
          frameNumber: planEv?.frame_number ?? (idx + 1),
          gain: planEv?.gain ?? 0.5,
          duck: planEv?.duck ?? false,
          prompt: planEv?.prompt || item.label || "",
          audioUrl: item.previewUrl || item.downloadUrl || "",
          fileName: item.label || `sfx_${idx}.mp3`,
        };
      });

  const providers = Array.from(new Set(displayItems.map((d) => d.provider)));
  const providerLabel = providers.includes("elevenlabs")
    ? providers.includes("local_synth")
      ? t("ElevenLabs + Синтез")
      : "ElevenLabs SFX API"
    : t("Локальный синтез");

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto p-1 pb-4">
      {/* Сводная карточка */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-white/10 bg-gradient-to-r from-emerald-500/5 via-violet-500/5 to-transparent p-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
            <Volume2 className="h-5 w-5" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <span className="text-sm font-semibold text-foreground">{t("Звуки сопровождения (SFX)")}</span>
              <span className="rounded-md bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-300 border border-emerald-500/30">
                {t("Готово · {n} файл(ов)", { n: displayItems.length })}
              </span>
            </div>
            <p className="text-xs text-muted-foreground mt-0.5">
              {t("Провайдер:")} <strong className="text-zinc-200">{providerLabel}</strong> · {t("Готовы к миксу в шаге «Сборка»")}
            </p>
          </div>
        </div>
      </div>

      {/* Список звуков с аудиоплеерами */}
      <div className="flex flex-col gap-2.5">
        {displayItems.map((item) => {
          const style = kindColors[item.kind.toLowerCase()] || {
            bg: "bg-white/5",
            text: "text-zinc-300",
            border: "border-white/10",
          };
          return (
            <div
              key={item.idx}
              className="flex flex-col gap-2 rounded-xl border border-white/10 bg-white/[0.02] hover:bg-white/[0.04] p-3.5 transition-colors"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2.5">
                  <span className="text-xs font-mono text-muted-foreground w-6">
                    #{item.idx + 1}
                  </span>
                  <span
                    className={cn(
                      "rounded-lg px-2.5 py-0.5 text-xs font-semibold uppercase tracking-wider border",
                      style.bg,
                      style.text,
                      style.border,
                    )}
                  >
                    {item.kind}
                  </span>
                  <span className="rounded-md bg-white/5 px-2 py-0.5 text-xs font-mono text-zinc-300 border border-white/10">
                    {t("{start} с (+{dur} с)", { start: item.tStart.toFixed(1), dur: item.duration.toFixed(1) })}
                  </span>
                  <span className="rounded-md bg-white/5 px-2 py-0.5 text-xs text-zinc-400 border border-white/10">
                    {t("Кадр {n}", { n: item.frameNumber })}
                  </span>
                  {item.duck && (
                    <span className="rounded-md bg-blue-500/10 px-2 py-0.5 text-[11px] text-blue-300 border border-blue-500/20">
                      Duck
                    </span>
                  )}
                  <span className="text-[11px] font-mono text-zinc-400">
                    {t("Громкость: {n}%", { n: Math.round(item.gain * 100) })}
                  </span>
                </div>

                <div className="flex items-center gap-2">
                  <span
                    className={cn(
                      "rounded px-1.5 py-0.5 text-[10px] font-medium border",
                      item.provider === "elevenlabs"
                        ? "bg-violet-500/10 text-violet-300 border-violet-500/20"
                        : "bg-zinc-500/10 text-zinc-300 border-zinc-500/20",
                    )}
                  >
                    {item.provider === "elevenlabs" ? "ElevenLabs" : t("Синтез")}
                  </span>
                  <Button size="sm" variant="ghost" className="h-7 w-7 p-0 text-muted-foreground hover:text-foreground" asChild>
                    <a href={item.audioUrl} download={item.fileName} title={t("Скачать аудио")}>
                      <Download className="h-3.5 w-3.5" />
                    </a>
                  </Button>
                </div>
              </div>

              {item.prompt && (
                <p className="text-xs text-zinc-300 italic pl-8 leading-relaxed">
                  «{item.prompt}»
                </p>
              )}

              <div className="pl-8 pt-0.5 max-w-xl">
                <NodeAudioMiniPlayer
                  src={item.audioUrl}
                  label={item.fileName}
                />
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
