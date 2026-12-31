import { api, type ProjectAsset } from "@/lib/api";
import { composeItemText, itemText, resolveItemAttrs } from "@/lib/item-characteristics";
import type { LitFrameGallery, LitLocationGallery } from "@/lib/light-types";
import type { ArtifactDTO, FrameDTO, NodeRunStatus, ProjectDetail } from "@/lib/types";
import { MIN_GENERAL_PLAN_CHARS } from "@/lib/node-run-status";
import { isEnrichNode } from "@/lib/node-prompts";
import {
  projectHasXlsx,
  ROW_VOICEOVER_V8,
  SHEET_PLAN_V8,
} from "@/lib/xlsx-sheets";
import { readUserPrefs } from "./user-prefs.ts";

function labelLang(): "ru" | "en" {
  try {
    return readUserPrefs().lang === "en" ? "en" : "ru";
  } catch {
    return "ru";
  }
}

export type NodeResultItemKind =
  | "text"
  | "image"
  | "video"
  | "audio"
  | "file"
  | "xlsx"
  | "frames";

/** Место единицы результата на доске монтажа. */
export type NodeResultPlacement =
  | { kind: "frame"; frameNumbers: number[] }
  | { kind: "scene"; sceneIndex: number }
  | { kind: "full" };

export interface NodeResultItem {
  id: string;
  label: string;
  kind: NodeResultItemKind;
  previewUrl?: string | null;
  downloadUrl?: string | null;
  content?: string | null;
  /** Путь на диске — для замены hero-файла. */
  filePath?: string | null;
  frameNumber?: number;
  /** Куда на доске ложится единица (кадр/сцена/общая строка). */
  placement?: NodeResultPlacement;
}

export type NodeResultReplaceMode = "text" | "xlsx" | "assets" | "studio" | "none";

export type NodeResultViewMode =
  | "default"
  | "director_plan"
  | "xlsx_general_plan"
  | "voiceover_wide"
  | "xlsx_split_row"
  | "frame_prompts"
  | "frame_images"
  | "frame_videos"
  | "topic_edit"
  | "html_report"
  | "sfx_plan"
  | "sfx_gen";

export interface NodeResultSnapshot {
  hasResult: boolean;
  itemCount: number;
  summary: string;
  items: NodeResultItem[];
  replaceMode: NodeResultReplaceMode;
  viewMode: NodeResultViewMode;
  /** Поле проекта для текстовой замены (plan / script). */
  textField?: "general_plan" | "script_text";
}

export interface NodeResultContext {
  project: ProjectDetail | null | undefined;
  artifacts: ArtifactDTO[];
  assets: ProjectAsset[];
  frames: FrameDTO[];
  mediaImages: ProjectAsset[];
  mediaVideos: ProjectAsset[];
  /** Готовые изображения световых нод — для компактного превью в карточке. */
  lightLocations?: LitLocationGallery | null;
  lightFrames?: LitFrameGallery | null;
}

function meaningfulGeneralPlan(project: ProjectDetail | null | undefined): string | null {
  const text = project?.general_plan?.trim();
  if (!text || text.length < MIN_GENERAL_PLAN_CHARS) return null;
  return text;
}

function filterArtifacts(list: ArtifactDTO[], nodeType: string): ArtifactDTO[] {
  if (nodeType.includes("image") || nodeType === "images" || nodeType === "hitl_images") {
    return list.filter((a) => a.kind.includes("image") || a.kind.includes("scene"));
  }
  if (nodeType.includes("video") || nodeType === "videos" || nodeType === "hitl_videos") {
    return list.filter((a) => a.kind.includes("video") && !a.kind.includes("final"));
  }
  if (nodeType === "hero" || nodeType === "hitl_hero") {
    return list.filter((a) => a.kind.includes("hero"));
  }
  if (nodeType === "items") {
    return list.filter((a) => a.kind.includes("item"));
  }
  if (nodeType === "audio") {
    return list.filter((a) => a.kind === "audio" || a.kind.includes("subtitle"));
  }
  if (nodeType === "music") {
    return list.filter((a) => a.kind === "music" || a.kind.includes("music"));
  }
  if (nodeType === "assemble" || nodeType === "hitl_final") {
    return list.filter((a) => a.kind.includes("final"));
  }
  if (nodeType === "sfx" || nodeType === "sfx_gen") {
    return list.filter((a) => a.kind.includes("sfx") || a.kind.includes("sound"));
  }
  if (nodeType === "sfx_plan") {
    return list.filter((a) => a.kind.includes("sfx_plan"));
  }
  return [];
}

function mediaKind(path: string, kindHint: string): NodeResultItemKind {
  const hint = (kindHint || "").toLowerCase();
  if (/\.(mp4|webm)$/i.test(path) || hint.includes("video") || hint.includes("final")) {
    return "video";
  }
  if (
    /\.(mp3|wav|m4a|ogg|aac|flac)$/i.test(path) ||
    hint === "audio" ||
    hint === "music" ||
    hint.includes("music")
  ) {
    return "audio";
  }
  if (
    /\.(png|jpe?g|webp|gif)$/i.test(path) ||
    hint.includes("image") ||
    hint.includes("hero") ||
    hint.includes("scene")
  ) {
    return "image";
  }
  return "file";
}

/** Уникальные файлы по basename (assets+artifacts часто дублируют один path). */
function dedupeResultItems(items: NodeResultItem[]): NodeResultItem[] {
  const seen = new Set<string>();
  const out: NodeResultItem[] = [];
  for (const item of items) {
    const raw = (item.filePath || item.downloadUrl || item.previewUrl || item.id || "")
      .toLowerCase()
      .replace(/\\/g, "/");
    const base = raw.split("/").pop() || raw;
    if (!base || seen.has(base)) continue;
    seen.add(base);
    out.push(item);
  }
  return out;
}

function artifactItems(arts: ArtifactDTO[]): NodeResultItem[] {
  return arts.map((a) => {
    const path = a.path || "";
    const meta = (a.meta || {}) as Record<string, unknown>;
    const metaDesc = typeof meta.description === "string" && meta.description.trim()
      ? meta.description.trim()
      : undefined;
    const metaIdx = typeof meta.item_index === "number"
      ? meta.item_index
      : (typeof meta.hero_index === "number" ? meta.hero_index : undefined);
    // Картинка конкретного кадра-шота (S1-K1…): подпись — код кадра, иначе в
    // сетке все карточки выглядели одинаково как «scene_image».
    const shotId = typeof meta.shot_id === "string" ? meta.shot_id.trim() : "";
    // Версия картинки: uuid при перерисовке не меняется, поэтому без `?v=mtime`
    // браузер держит старый файл/миниатюру из кэша.
    const version = typeof meta.mtime === "number" ? meta.mtime : null;
    const fileUrl = version
      ? `${api.artifactFileUrl(a.uuid)}?v=${version}`
      : api.artifactFileUrl(a.uuid);

    return {
      id: a.uuid,
      label: shotId || (metaIdx ? `№${metaIdx}` : a.kind),
      kind: mediaKind(path, a.kind || ""),
      previewUrl: fileUrl,
      downloadUrl: fileUrl,
      filePath: path || null,
      content: metaDesc,
      frameNumber: shotId && typeof meta.frame_number === "number"
        ? meta.frame_number
        : (typeof metaIdx === "number" ? metaIdx : undefined),
    };
  });
}

function assetItems(assets: ProjectAsset[]): NodeResultItem[] {
  return assets.map((a) => {
    const path = a.path || "";
    const voiceover = (a as { voiceover?: string }).voiceover;
    const kind: NodeResultItemKind =
      a.kind === "xlsx" ? "xlsx" : mediaKind(path, a.kind || "");
    return {
      id: String(a.id),
      label: a.label || a.kind || a.id,
      kind,
      previewUrl: a.preview_url,
      downloadUrl: a.preview_url || undefined,
      content: voiceover ?? undefined,
      filePath: path || null,
      frameNumber: a.frame_id ?? undefined,
    };
  });
}

function xlsxAsset(assets: ProjectAsset[]): ProjectAsset | undefined {
  return assets.find((a) => a.id === "project.xlsx" || a.kind === "xlsx");
}

function textAsset(assets: ProjectAsset[], name: string): ProjectAsset | undefined {
  return assets.find((a) => a.id === name || a.label === name);
}

/** Зелёный кубик — только когда шаг реально завершён (не из общего xlsx). */
export function gateNodeResultVisibility(
  snapshot: NodeResultSnapshot,
  nodeType: string,
  nodeStatus?: NodeRunStatus,
): NodeResultSnapshot {
  if (nodeStatus === "done" || nodeStatus === "waiting_hitl") {
    if (!snapshot.hasResult) {
      return {
        ...snapshot,
        hasResult: true,
        summary: snapshot.summary || (labelLang() === "en" ? "Step completed" : "Шаг завершён"),
      };
    }
    return snapshot;
  }
  if (nodeType === "topic") {
    return snapshot;
  }
  // Реальные артефакты (final mp4 и т.п.) не прячем из‑за unknown/stale NodeRun:
  // иначе assemble при assembled показывает «ещё не готов» при готовом файле.
  if (snapshot.hasResult && snapshot.itemCount > 0) {
    return snapshot;
  }
  if (
    nodeStatus === "pending" ||
    nodeStatus === "skipped" ||
    nodeStatus === "running" ||
    nodeStatus === "failed"
  ) {
    return { ...snapshot, hasResult: false, itemCount: 0 };
  }
  // nodeStatus undefined — доверяем computeNodeResult (не гасим hasResult).
  return snapshot;
}

export function resolveNodeResult(
  nodeType: string,
  ctx: NodeResultContext,
  nodeStatus?: NodeRunStatus,
  nodeKey?: string | null,
): NodeResultSnapshot {
  const snapshot = computeNodeResult(nodeType, ctx, nodeKey, nodeStatus);
  return gateNodeResultVisibility(snapshot, nodeType, nodeStatus);
}

function computeNodeResult(
  nodeType: string,
  ctx: NodeResultContext,
  nodeKey?: string | null,
  nodeStatus?: NodeRunStatus,
): NodeResultSnapshot {
  const en = labelLang() === "en";
  const empty = (
    summary: string,
    replaceMode: NodeResultReplaceMode = "none",
    viewMode: NodeResultViewMode = "default",
  ): NodeResultSnapshot => ({
    hasResult: false,
    itemCount: 0,
    summary,
    items: [],
    replaceMode,
    viewMode,
  });

  const ready = (
    items: NodeResultItem[],
    summary: string,
    replaceMode: NodeResultReplaceMode,
    viewMode: NodeResultViewMode = "default",
    textField?: NodeResultSnapshot["textField"],
  ): NodeResultSnapshot => ({
    hasResult: items.length > 0,
    itemCount: items.length,
    summary,
    items,
    replaceMode,
    viewMode,
    textField,
  });

  const project = ctx.project;
  const arts = filterArtifacts(ctx.artifacts, nodeType);

  // Текстовая нода света показывает свою галерею профилей; резолверу нужен
  // только признак открываемого результата.
  if (/^n_excel_gpt_pk_light(?:_\d+)?$/.test(nodeKey ?? "")) {
    return ready(
      [{ id: "light_node_results", label: en ? "Light and effects" : "Свет и эффекты", kind: "text", content: "" }],
      en ? "Light and effects" : "Свет и эффекты",
      "none",
      "default",
    );
  }

  if (nodeType === "locations_light" || nodeType === "images_light") {
    const isLocations = nodeType === "locations_light";
    const gallery = isLocations ? ctx.lightLocations : ctx.lightFrames;
    const items: NodeResultItem[] = (gallery?.items ?? [])
      .filter((item) => Boolean(item.preview_url))
      .map((item) => {
        const isFrame = "shot_id" in item;
        const id = isFrame ? item.shot_id : item.code;
        const label = item.name || (isFrame ? item.shot_id : item.location_id);
        return {
          id,
          label,
          kind: "image",
          previewUrl: item.preview_url,
          downloadUrl: item.preview_url,
          filePath: item.image_path ?? null,
        };
      });
    const noun = isLocations ? (en ? "locations" : "локаций") : (en ? "frames" : "кадров");
    const summary = gallery
      ? en
        ? `${gallery.ready} lit · ${gallery.total} ${noun}${gallery.stale ? ` · ${gallery.stale} stale` : ""}`
        : `${gallery.ready} со светом · ${gallery.total} ${noun}${gallery.stale ? ` · ${gallery.stale} устарело` : ""}`
      : isLocations
        ? en
          ? "Locations with light"
          : "Локации со светом"
        : en
          ? "Frames with light"
          : "Кадры со светом";
    if (items.length) return ready(items, summary, "none", "default");
    return empty(
      isLocations
        ? en
          ? "Locations with light have not been generated yet"
          : "Локации со светом ещё не сгенерированы"
        : en
          ? "Frames with light have not been generated yet"
          : "Кадры со светом ещё не сгенерированы",
      "none",
      "default",
    );
  }

  switch (nodeType) {
    case "topic": {
      const text = project?.topic?.trim() ?? "";
      return {
        hasResult: Boolean(text),
        itemCount: 1,
        summary: text
          ? en
            ? "Video topic is set"
            : "Тема ролика задана"
          : en
            ? "Enter the video topic"
            : "Укажите тему ролика",
        items: [
          {
            id: "topic",
            label: en ? "Video topic" : "Тема ролика",
            kind: "text",
            content: text,
          },
        ],
        replaceMode: "text",
        viewMode: "topic_edit",
      };
    }

    case "plan":
    case "hitl_gate": {
      const planText = meaningfulGeneralPlan(project);
      if (planText) {
        return {
          hasResult: true,
          itemCount: 1,
          summary: en
            ? `Director's script is ready (${planText.length.toLocaleString("en-US")} chars)`
            : `Режиссёрский сценарий готов (${planText.length.toLocaleString("ru-RU")} симв.)`,
          items: [
            { id: "general_plan", label: en ? "Director's script" : "Режиссёрский сценарий", kind: "text", content: planText },
          ],
          replaceMode: "text",
          viewMode: "director_plan",
          textField: "general_plan",
        };
      }
      return empty(en ? "Script has not been generated yet" : "Сценарий ещё не сгенерирован", "text", "director_plan");
    }

    case "script": {
      const text = project?.script_text?.trim();
      if (text) {
        return ready(
          [{ id: "script_text", label: en ? "Voiceover script" : "Закадровый текст", kind: "text", content: text }],
          en ? "Voiceover script is ready" : "Закадровый текст готов",
          "text",
          "voiceover_wide",
          "script_text",
        );
      }
      const voiceFile = textAsset(ctx.assets, "voiceover.txt");
      if (voiceFile) {
        return {
          hasResult: true,
          itemCount: 1,
          summary: "voiceover.txt",
          items: [
            {
              id: voiceFile.id,
              label: "voiceover.txt",
              kind: "file",
              downloadUrl: voiceFile.preview_url,
            },
          ],
          replaceMode: "text",
          viewMode: "voiceover_wide",
          textField: "script_text",
        };
      }
      return {
        hasResult: true,
        itemCount: 0,
        summary: en ? "Voiceover script is not set yet" : "Закадровый текст ещё не задан",
        items: [{ id: "script_text", label: en ? "Voiceover script" : "Закадровый текст", kind: "text", content: "" }],
        replaceMode: "text",
        viewMode: "voiceover_wide",
        textField: "script_text",
      };
    }

    case "split": {
      if (ctx.frames.length > 0) {
        return {
          hasResult: true,
          itemCount: ctx.frames.length,
          summary: en
            ? `Storyboard is ready (${ctx.frames.length} frames)`
            : `Раскадровка готова (${ctx.frames.length} кадров)`,
          items: [{ id: "split_row", label: en ? "Breakdown" : "Разбивка", kind: "frames" }],
          replaceMode: "studio",
          viewMode: "xlsx_split_row",
        };
      }
      return empty(en ? "Storyboard has not been created yet" : "Раскадровка ещё не создана", "studio", "xlsx_split_row");
    }

    case "scene_design":
    case "sd_assemble": {
      if (ctx.frames.length > 0) {
        return {
          hasResult: true,
          itemCount: ctx.frames.length,
          summary: en ? "Scenes and frame attributes (sheet “plan”)" : "Сцены и атрибуты кадров (лист «план»)",
          items: [{ id: "scene_design_row", label: en ? "Scenes" : "Сцены", kind: "frames" }],
          replaceMode: "studio",
          viewMode: "xlsx_split_row",
        };
      }
      return empty(en ? "Scenes have not been assembled yet" : "Сцены ещё не собраны", "studio", "xlsx_split_row");
    }

    case "sd_agent": {
      if (ctx.frames.length > 0) {
        return {
          hasResult: true,
          itemCount: ctx.frames.length,
          summary: en
            ? "Agent slice is in staging cells; frames will follow after assembly"
            : "Срез агента лёг в staging-ячейки; кадры — после сборки",
          items: [{ id: "sd_agent_row", label: en ? "Scene agent" : "Агент сцен", kind: "frames" }],
          replaceMode: "studio",
          viewMode: "xlsx_split_row",
        };
      }
      return empty(en ? "Agent has not run yet" : "Агент ещё не отработал", "studio", "xlsx_split_row");
    }

    case "hero":
    case "hitl_hero": {
      const heroAssets = ctx.assets.filter(
        (a) => a.kind === "hero_reference" || a.kind === "hero",
      );
      const items = dedupeResultItems([
        ...artifactItems(arts.filter((a) => a.kind.includes("hero"))),
        ...assetItems(heroAssets),
      ]);
      if (items.length) {
        const descriptions = project?.hero_descriptions ?? [];
        const enriched = items.map((item, i) => ({
          ...item,
          content: item.content?.trim() || descriptions[i] || descriptions[0] || item.label,
        }));
        return ready(
          enriched,
          en ? `${items.length} character references` : `${items.length} reference персонажей`,
          "assets",
          "frame_images",
        );
      }
      if ((project?.hero_descriptions?.length ?? 0) > 0) {
        return ready(
          (project?.hero_descriptions ?? []).map((d, i) => ({
            id: `hero_desc_${i}`,
            label: en ? `Character ${i + 1}` : `Персонаж ${i + 1}`,
            kind: "text" as const,
            content: d,
          })),
          en ? "Character descriptions without images" : "Описания персонажей без картинок",
          "assets",
        );
      }
      const isDoneHero =
        nodeStatus === "done" ||
        Boolean((project?.meta as Record<string, unknown> | undefined)?.hero_skipped_empty);
      if (isDoneHero) {
        return ready(
          [
            {
              id: "hero_empty",
              label: en ? "Characters are not required" : "Персонажи не требуются",
              kind: "text" as const,
              content: en
                ? "This video's script has no characters (hero). The step completed successfully — no character is required to create the video."
                : "В сценарии этого ролика нет персонажей (hero). Шаг успешно завершён — для создания видео персонаж не требуется.",
            },
          ],
          en ? "0 characters (not required for this video)" : "0 персонажей (не требуются для ролика)",
          "assets",
          "default",
        );
      }
      return empty(en ? "Characters have not been generated yet" : "Персонажи ещё не сгенерированы", "assets");
    }

    case "locations": {
      const locationAssets = ctx.assets.filter((a) =>
        a.kind === "location_reference" || /[/\\]backgrounds[/\\]topdown[/\\]/i.test(a.path ?? ""),
      );
      const items = dedupeResultItems([
        ...artifactItems(ctx.artifacts.filter((a) => a.kind === "location_reference")),
        ...assetItems(locationAssets),
      ]);
      return items.length
        ? ready(items, en ? `${items.length} locations` : `${items.length} локаций`, "assets")
        : empty(
            en ? "Location references have not been generated yet" : "Референсы локаций ещё не сгенерированы",
            "assets",
          );
    }

    case "backgrounds": {
      // Фоны локаций: PNG в data/videos/<slug>/backgrounds/f0N.png лежат и
      // артефактами background_reference, и файлами на диске. Показываем те же
      // карточки с картинкой, что у персонажей, — владелец просил одинаковый
      // интерфейс и механику («результаты как в персонажах»).
      const isLocationReference = (a: { kind: string; path?: string | null }) =>
        a.kind === "location_reference" || /[/\\]backgrounds[/\\]topdown[/\\]/i.test(a.path ?? "");
      const isBgAsset = (a: ProjectAsset) =>
        !isLocationReference(a) && (a.kind.includes("background") || /[/\\]backgrounds[/\\]/i.test(a.path ?? ""));
      const bgAssets = ctx.assets.filter(isBgAsset);
      const bgItems = dedupeResultItems([
        ...artifactItems(arts.filter((a) => a.kind.includes("background"))),
        ...assetItems(bgAssets),
      ]).sort((a, b) => {
        const code = (it: NodeResultItem) =>
          (it.filePath || it.downloadUrl || it.previewUrl || it.id || "").match(/f(\d{2})\.png/i);
        const ai = code(a);
        const bi = code(b);
        return ai && bi ? parseInt(ai[1], 10) - parseInt(bi[1], 10) : 0;
      });
      // Стиль, в котором рисуются фоны. Бэкенд пишет его в meta артефакта
      // (`/api/projects/{id}/backgrounds` отдаёт тот же стиль) и кэширует в
      // project.meta.background_style. Показываем в результатах, чтобы было
      // видно: фон ушёл в визуал проекта, а не в реализм.
      const cachedStyle = (project?.meta as Record<string, unknown> | undefined)
        ?.background_style;
      const cachedStyleName =
        cachedStyle && typeof cachedStyle === "object"
          ? String((cachedStyle as Record<string, unknown>).name ?? "").trim()
          : "";
      const artifactStyleName = ctx.artifacts
        .filter((a) => a.kind.includes("background"))
        .map((a) => String((a.meta as Record<string, unknown> | undefined)?.style ?? "").trim())
        .find((name) => name.length > 0);
      const styleName = cachedStyleName || artifactStyleName || "";
      if (bgItems.length) {
        const styleItems: NodeResultItem[] = styleName
          ? [
              {
                id: "background_style",
                label: en ? "Background style" : "Стиль фонов",
                kind: "text",
                content: en ? `Project style: ${styleName}` : `Стиль проекта: ${styleName}`,
              },
            ]
          : [];
        const summary = styleName
          ? en
            ? `${bgItems.length} location backgrounds · style ${styleName}`
            : `${bgItems.length} фонов локаций · стиль ${styleName}`
          : en
            ? `${bgItems.length} location backgrounds`
            : `${bgItems.length} фонов локаций`;
        return ready([...styleItems, ...bgItems], summary, "assets", "frame_images");
      }
      return empty(en ? "Backgrounds have not been generated yet" : "Фоны ещё не сгенерированы", "assets", "frame_images");
    }

    case "items": {
      // Только предметы: kind item_* или файл в папке items/objects. Подстрочный
      // `includes("item")` ловил лишнее (например, путь со словом в имени
      // проекта), из-за чего в результатах предметов мелькали персонажи.
      const isItemAsset = (a: ProjectAsset) =>
        a.kind.includes("item") || /[/\\](items|objects)[/\\]/i.test(a.path ?? "");
      const itemAssets = ctx.assets.filter(isItemAsset);
      const rawItems = dedupeResultItems([
        ...artifactItems(arts.filter((a) => a.kind.includes("item"))),
        ...assetItems(itemAssets),
      ]);
      if (rawItems.length) {
        // Сортируем строго по возрастанию индекса предмета (predmet1, predmet2, ...),
        // чтобы порядок картинок не зависел от order_by id desc в БД.
        const items = [...rawItems].sort((a, b) => {
          const getIdx = (it: NodeResultItem) => {
            if (typeof it.frameNumber === "number") return it.frameNumber;
            const m = (it.filePath || it.downloadUrl || it.previewUrl || it.id || "").match(/predmet(\d+)/i);
            return m ? parseInt(m[1], 10) : 999;
          };
          return getIdx(a) - getIdx(b);
        });

        const descriptions = project?.item_descriptions ?? [];
        const enriched = items.map((item, i) => {
          const m = (item.filePath || item.downloadUrl || item.previewUrl || item.id || "").match(/predmet(\d+)/i);
          const itemIdx = typeof item.frameNumber === "number"
            ? item.frameNumber
            : (m ? parseInt(m[1], 10) : i + 1);
          const descFromProject = descriptions[itemIdx - 1];
          const attrs = resolveItemAttrs(project ?? undefined, itemIdx);
          const text =
            composeItemText(attrs) ||
            itemText(item.content) ||
            itemText(descFromProject) ||
            (en ? "Characteristics not saved" : "Характеристики не сохранены");
          return {
            ...item,
            content: text,
            label: en ? `Item ${itemIdx}: ${text}` : `Предмет ${itemIdx}: ${text}`,
          };
        });
        return ready(
          enriched,
          en ? `${items.length} item references` : `${items.length} reference предметов`,
          "assets",
          "frame_images",
        );
      }
      if ((project?.item_descriptions?.length ?? 0) > 0) {
        return ready(
          (project?.item_descriptions ?? []).map((d, i) => ({
            id: `item_desc_${i}`,
            label: en ? `Item ${i + 1}` : `Предмет ${i + 1}`,
            kind: "text" as const,
            content:
              composeItemText(resolveItemAttrs(project ?? undefined, i + 1)) ||
              (en ? "Characteristics not saved" : "Характеристики не сохранены"),
          })),
          en ? "Item descriptions without images" : "Описания предметов без картинок",
          "assets",
        );
      }
      const isDoneItems =
        nodeStatus === "done" ||
        Boolean((project?.meta as Record<string, unknown> | undefined)?.items_skipped_empty);
      if (isDoneItems) {
        return ready(
          [
            {
              id: "items_empty",
              label: en ? "Items are not required" : "Предметы не требуются",
              kind: "text" as const,
              content: en
                ? "This video's script has no key items (props). The step completed successfully — no items are required to create the video.\n\nIf you want to generate props, add item descriptions in the properties of the “Items” node and run the step again."
                : "В сценарии этого ролика нет ключевых предметов (реквизита). Шаг успешно завершён — для создания видео предметы не требуются.\n\nЕсли хотите сгенерировать реквизит, добавьте описания предметов в свойствах ноды «Предметы» и запустите шаг ещё раз.",
            },
          ],
          en ? "0 items (not required for this video)" : "0 предметов (не требуются для ролика)",
          "assets",
          "default",
        );
      }
      return empty(en ? "Items have not been generated yet" : "Предметы ещё не сгенерированы", "assets");
    }

    case "excel_gpt":
    case "enrich_1":
    case "enrich_2":
    case "enrich_3":
    case "enrich_4":
    case "enrich_5":
    case "enrich": {
      if (nodeKey?.endsWith("_fw_report") && project?.id) {
        const url = api.projectShotsReportUrl(project.id);
        return ready(
          [
            {
              id: "shots_report",
              label: en ? "Frames report" : "Отчёт кадров",
              kind: "file",
              downloadUrl: url,
              previewUrl: url,
            },
          ],
          en ? "HTML frames report + prompts/QC" : "HTML-отчёт кадров + промты/QC",
          "none",
          "html_report",
        );
      }
      const meta = project?.meta as
        | {
            xlsx_snapshots_by_node?: Record<string, { name?: string }>;
            excel_gpt_nodes?: Record<
              string,
              { lastReplyPath?: string; lastReplyAt?: string }
            >;
            gpt_operator_results?: Record<
              string,
              { replyPreview?: string; outputPaths?: string[] }
            >;
          }
        | undefined;
      const last =
        nodeKey && meta?.gpt_operator_results?.[nodeKey]
          ? meta.gpt_operator_results[nodeKey]
          : undefined;
      const cfg =
        nodeKey && meta?.excel_gpt_nodes?.[nodeKey]
          ? meta.excel_gpt_nodes[nodeKey]
          : undefined;
      const replyPreview = String(last?.replyPreview || "").trim();
      const hasReplyMeta = Boolean(replyPreview || cfg?.lastReplyPath);
      const xlsx = xlsxAsset(ctx.assets);
      const snapMeta = meta?.xlsx_snapshots_by_node;
      const snapName =
        nodeKey && snapMeta?.[nodeKey]?.name
          ? String(snapMeta[nodeKey].name)
          : null;
      if ((hasReplyMeta || snapName) && xlsx && project?.id) {
        const items: NodeResultItem[] = [
          {
            id: xlsx.id,
            label: snapName || "project.xlsx",
            kind: "xlsx",
            downloadUrl: api.downloadProjectXlsx(project.id, {
              nodeKey: nodeKey ?? undefined,
            }),
          },
        ];
        if (replyPreview) {
          items.push({
            id: "gpt_reply",
            label: en ? "GPT reply" : "Ответ GPT",
            kind: "text",
            content: replyPreview,
          });
        }
        return ready(
          items,
          snapName
            ? en
              ? `Excel snapshot: ${snapName}`
              : `Снимок Excel: ${snapName}`
            : hasReplyMeta
              ? en
                ? "Excel + GPT reply"
                : "Excel + ответ GPT"
              : en
                ? "Excel spreadsheet"
                : "Таблица Excel",
          "xlsx",
          "default",
        );
      }
      if (replyPreview) {
        return ready(
          [
            {
              id: "gpt_reply",
              label: en ? "GPT reply" : "Ответ GPT",
              kind: "text",
              content: replyPreview,
            },
          ],
          "",
          "text",
        );
      }
      if (hasReplyMeta) {
        // Путь есть, текст подтянет панель через /gpt-operator/.../resolve
        return {
          hasResult: true,
          itemCount: 1,
          summary: "",
          items: [
            {
              id: "gpt_reply_path",
              label: en ? "GPT reply" : "Ответ GPT",
              kind: "text",
              content: "",
            },
          ],
          replaceMode: "none",
          viewMode: "default",
        };
      }
      return empty(en ? "GPT operator has not run yet" : "Оператор GPT ещё не запускался", "xlsx", "default");
    }

    case "image_prompts": {
      const withPrompt = ctx.frames.filter((f) => f.image_prompt?.trim());
      if (withPrompt.length) {
        return ready(
          withPrompt.map((f) => ({
            id: `frame_${f.id}`,
            label: en ? `Frame ${f.number}` : `Кадр ${f.number}`,
            kind: "text" as const,
            content: f.image_prompt,
            frameNumber: f.number,
          })),
          en ? `Image prompts: ${withPrompt.length} frames` : `Промты картинок: ${withPrompt.length} кадров`,
          "studio",
          "frame_prompts",
        );
      }
      return empty(en ? "Image prompts are not ready yet" : "Промты картинок ещё не готовы", "studio", "frame_prompts");
    }

    case "images":
    case "hitl_images": {
      const frameById = new Map(ctx.frames.map((f) => [f.id, f]));
      const fromMedia = ctx.mediaImages.filter((a) => a.preview_url).map((a) => {
        const fr = a.frame_id != null ? frameById.get(a.frame_id) : undefined;
        const base = assetItems([a])[0];
        return {
          ...base,
          content: (a as { voiceover?: string }).voiceover || fr?.voiceover_text || base.content,
        };
      });
      const fromArts = artifactItems(arts.filter((a) => a.kind === "scene_image"));
      // Кадров-шотов больше, чем сцен: если по артефактам картинок больше —
      // показываем их, иначе остаётся старая раскладка по кадрам-сценам.
      const items = (fromArts.length >= fromMedia.length ? fromArts : fromMedia).filter(
        (i) => i.previewUrl,
      ).sort((a, b) => a.label.localeCompare(b.label, undefined, { numeric: true }));
      if (items.length) {
        return ready(items, en ? `${items.length} images` : `${items.length} картинок`, "assets", "frame_images");
      }
      return empty(en ? "Images have not been generated yet" : "Картинки ещё не сгенерированы", "assets", "frame_images");
    }

    case "animation_prompts": {
      const withPrompt = ctx.frames.filter((f) => f.animation_prompt?.trim());
      const imgByNumber = new Map<number, string>();
      const imgByFrameId = new Map<number, string>();
      for (const m of ctx.mediaImages) {
        if (m.preview_url) {
          if (m.frame_id != null) imgByFrameId.set(m.frame_id, m.preview_url);
        }
      }
      if (withPrompt.length) {
        return ready(
          withPrompt.map((f) => ({
            id: `frame_${f.id}`,
            label: en ? `Frame ${f.number}` : `Кадр ${f.number}`,
            kind: "text" as const,
            previewUrl: imgByFrameId.get(f.id) ?? null,
            content: f.animation_prompt,
            frameNumber: f.number,
          })),
          en ? `Animation prompts: ${withPrompt.length} frames` : `Промты анимации: ${withPrompt.length} кадров`,
          "studio",
          "frame_prompts",
        );
      }
      return empty(en ? "Animation prompts are not ready yet" : "Промты анимации ещё не готовы", "studio", "frame_prompts");
    }

    case "videos":
    case "hitl_videos": {
      const fromMedia = assetItems(ctx.mediaVideos).filter((i) => i.previewUrl);
      const fromArts = artifactItems(arts);
      const items = fromMedia.length ? fromMedia : fromArts;
      if (items.length) {
        return ready(items, en ? `${items.length} videos` : `${items.length} видео`, "assets", "frame_videos");
      }
      return empty(en ? "Videos have not been generated yet" : "Видео ещё не сгенерированы", "assets", "frame_videos");
    }

    case "audio": {
      const audioAssets = ctx.assets.filter(
        (a) => a.kind === "audio" || a.kind.includes("subtitle"),
      );
      const items = dedupeResultItems([
        ...artifactItems(arts),
        ...assetItems(audioAssets),
      ]);
      if (items.length) {
        return ready(items, en ? `${items.length} audio files` : `${items.length} аудио-файлов`, "assets");
      }
      return empty(en ? "Audio has not been generated yet" : "Аудио ещё не сгенерировано", "assets");
    }

    case "music": {
      const musicAssets = ctx.assets.filter(
        (a) => a.kind === "music" || /[/\\]music[/\\]/i.test(a.path || ""),
      );
      const items = dedupeResultItems([
        ...artifactItems(arts),
        ...assetItems(musicAssets),
      ]);
      if (items.length) {
        return ready(items, en ? `Music: ${items.length} file(s)` : `Музыка: ${items.length} файл(ов)`, "assets");
      }
      return empty(en ? "Music has not been generated yet" : "Музыка ещё не сгенерирована", "assets");
    }

    case "sfx_plan": {
      const meta = project?.meta as Record<string, unknown> | undefined;
      const aiJobs = meta?.ai_jobs as Record<string, unknown> | undefined;
      const sfxPlanObj = (aiJobs?.sfx_plan || meta?.sfx_plan) as Record<string, unknown> | undefined;
      const sfxPlanAsset = ctx.assets.find(
        (a) => a.id === "sfx_plan.json" || a.kind === "sfx_plan" || a.path?.includes("sfx_plan.json"),
      );
      if (sfxPlanObj || sfxPlanAsset) {
        const eventsList = Array.isArray(sfxPlanObj?.events) ? sfxPlanObj.events : [];
        const count = eventsList.length;
        return {
          hasResult: true,
          itemCount: count || 1,
          summary: count
            ? en
              ? `Sound plan: ${count} events`
              : `План звуков: ${count} событий`
            : en
              ? "Sound plan is ready"
              : "План звуков готов",
          items: [
            {
              id: "sfx_plan",
              label: en ? "Sound plan (sfx_plan.json)" : "План звуков (sfx_plan.json)",
              kind: "file",
              downloadUrl: sfxPlanAsset?.preview_url,
            },
          ],
          replaceMode: "studio",
          viewMode: "sfx_plan",
        };
      }
      return empty(en ? "Sound plan has not been made yet" : "План звуков ещё не составлен", "studio");
    }

    case "sfx":
    case "sfx_gen": {
      const sfxAssets = ctx.assets.filter(
        (a) => a.kind === "sfx" || a.kind.includes("sound") || /[/\\]sfx[/\\]/i.test(a.path || ""),
      );
      const items = dedupeResultItems([
        ...artifactItems(arts),
        ...assetItems(sfxAssets),
      ]);
      const sfxGenerated = Boolean(
        (ctx.project?.meta as Record<string, unknown> | undefined)?.sfx_generated ||
          (ctx.project?.meta as Record<string, unknown> | undefined)?.sfx_ready,
      );
      if (items.length) {
        return {
          hasResult: true,
          itemCount: items.length,
          summary: en ? `Sounds: ${items.length} file(s)` : `Звуки: ${items.length} файл(ов)`,
          items,
          replaceMode: "assets",
          viewMode: "sfx_gen",
        };
      }
      return {
        hasResult: sfxGenerated,
        itemCount: 0,
        summary: sfxGenerated
          ? en
            ? "Sounds generated"
            : "Звуки сгенерированы"
          : en
            ? "Sounds have not been generated yet"
            : "Звуки ещё не сгенерированы",
        items: [],
        replaceMode: "assets",
        viewMode: "sfx_gen",
      };
    }

    case "assemble":
    case "hitl_final": {
      const finalArts = artifactItems(arts);
      const finalAssets = ctx.assets.filter((a) => a.kind.includes("final"));
      const items = dedupeResultItems([...finalArts, ...assetItems(finalAssets)]);
      if (items.length) {
        return ready(items, en ? "Final video is ready" : "Финальный ролик готов", "assets");
      }
      if (project?.status === "assembled") {
        return {
          hasResult: true,
          itemCount: 0,
          summary: en ? "Assembly completed" : "Сборка завершена",
          items: [],
          replaceMode: "assets",
          viewMode: "default",
        };
      }
      return empty(en ? "Final video has not been assembled yet" : "Финальный ролик ещё не собран", "assets");
    }

    case "publish": {
      if (project?.status === "published") {
        return {
          hasResult: true,
          itemCount: 0,
          summary: en ? "Published" : "Опубликовано",
          items: [],
          replaceMode: "none",
          viewMode: "default",
        };
      }
      return empty(en ? "In progress" : "В разработке", "none");
    }

    default: {
      if (isEnrichNode(nodeType)) {
        return computeNodeResult("enrich_1", ctx, nodeKey);
      }
      const generic = artifactItems(filterArtifacts(ctx.artifacts, nodeType)).slice(0, 8);
      if (generic.length) {
        return ready(generic, en ? `${generic.length} artifacts` : `${generic.length} артефактов`, "studio");
      }
      return empty(en ? "No result yet" : "Результата пока нет", "none");
    }
  }
}
