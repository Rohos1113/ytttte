import { readUserPrefs } from "./user-prefs.ts";

function labelLang(): "ru" | "en" {
  try {
    return readUserPrefs().lang === "en" ? "en" : "ru";
  } catch {
    return "ru";
  }
}

/** Массив-прокси: в EN отдаёт элементы en по индексу, сохраняя длину и методы массива. */
function pickList<T>(ru: readonly T[], en: readonly T[]): T[] {
  return new Proxy([...ru], {
    get(target, prop, receiver) {
      if (labelLang() === "en" && typeof prop === "string" && /^\d+$/.test(prop)) {
        const idx = Number(prop);
        if (idx < en.length) return en[idx];
      }
      return Reflect.get(target, prop, receiver);
    },
  }) as T[];
}

export type ExcelGptInputSource =
  | "project_xlsx"
  | "upload"
  | "voiceover"
  | "image"
  | "hero_refs"
  | "scene_images";

/** Роль ноды относительно пайплайна. */
export type ExcelGptWorkMode = "assist" | "review" | "transform";

export interface ExcelGptNodeConfig {
  label?: string;
  inputSource?: ExcelGptInputSource;
  uploadedFileName?: string;
  /** Превью загруженного изображения (/api/files?path=…). */
  uploadedPreviewUrl?: string | null;
  slotIndex?: number;
  workMode?: ExcelGptWorkMode;
  lastReplyPath?: string;
  lastReplyAt?: string;
}

export const EXCEL_GPT_NODE_TYPE = "excel_gpt";
export const EXCEL_GPT_STEP_CODE = "excel_gpt";

type WorkModeOption = { value: ExcelGptWorkMode; title: string; hint: string };
const WORK_MODE_OPTIONS_RU: WorkModeOption[] = [
  {
    value: "assist",
    title: "Участвует в работе",
    hint: "Шлёт ввод в GPT вместе с промтом как этап пайплайна.",
  },
  {
    value: "review",
    title: "Проверяет результат",
    hint: "Берёт уже готовые файлы/картинки и просит GPT проверить или дать вердикт.",
  },
  {
    value: "transform",
    title: "Преобразует ввод",
    hint: "Принимает файл или изображение и просит GPT изменить / описать / извлечь.",
  },
];
const WORK_MODE_OPTIONS_EN: WorkModeOption[] = [
  {
    value: "assist",
    title: "Participates in the work",
    hint: "Sends input to GPT together with the prompt as a pipeline step.",
  },
  {
    value: "review",
    title: "Checks the result",
    hint: "Takes finished files/images and asks GPT to check them or give a verdict.",
  },
  {
    value: "transform",
    title: "Transforms input",
    hint: "Takes a file or image and asks GPT to change / describe / extract.",
  },
];
export const WORK_MODE_OPTIONS: WorkModeOption[] = pickList(WORK_MODE_OPTIONS_RU, WORK_MODE_OPTIONS_EN);

type InputSourceOption = { value: ExcelGptInputSource; title: string; group: "data" | "media" };
const INPUT_SOURCE_OPTIONS_RU: InputSourceOption[] = [
  { value: "project_xlsx", title: "Кадры проекта", group: "data" },
  { value: "upload", title: "Свой файл", group: "data" },
  { value: "voiceover", title: "voiceover.txt", group: "data" },
  { value: "image", title: "Изображение", group: "media" },
  { value: "hero_refs", title: "Рефы персонажей", group: "media" },
  { value: "scene_images", title: "Картинки кадров", group: "media" },
];
const INPUT_SOURCE_OPTIONS_EN: InputSourceOption[] = [
  { value: "project_xlsx", title: "Project frames", group: "data" },
  { value: "upload", title: "Custom file", group: "data" },
  { value: "voiceover", title: "voiceover.txt", group: "data" },
  { value: "image", title: "Image", group: "media" },
  { value: "hero_refs", title: "Character refs", group: "media" },
  { value: "scene_images", title: "Frame images", group: "media" },
];
export const INPUT_SOURCE_OPTIONS: InputSourceOption[] = pickList(INPUT_SOURCE_OPTIONS_RU, INPUT_SOURCE_OPTIONS_EN);

export function isExcelGptNode(nodeType: string): boolean {
  return nodeType === EXCEL_GPT_NODE_TYPE || nodeType.startsWith("enrich_");
}

/** Нода «Отчёт: кадры + промты» — HTML, не Excel. */
export function isShotsReportNode(nodeKey?: string | null): boolean {
  return Boolean(nodeKey?.endsWith("_fw_report"));
}

export function isImageUploadName(fileName?: string | null): boolean {
  if (!fileName) return false;
  return /\.(png|jpe?g|webp|gif)$/i.test(fileName);
}

export function attachmentLabel(source: ExcelGptInputSource, fileName?: string): string {
  if (source === "voiceover") return "voiceover.txt";
  if (source === "hero_refs") return "characters/*";
  if (source === "scene_images") return "scenes/*";
  if (source === "image") return fileName?.trim() || "image.png";
  if (source === "upload") return fileName?.trim() || "upload.xlsx";
  return labelLang() === "en" ? "Project frames" : "Кадры проекта";
}

/** Номер слота 1..5 из node_key (n_excel_gpt_2) или meta/canvas. */
export function excelGptSlotIndex(
  nodeKey?: string | null,
  metaOrCanvasSlot?: number,
): number {
  if (typeof metaOrCanvasSlot === "number" && metaOrCanvasSlot >= 1 && metaOrCanvasSlot <= 5) {
    return metaOrCanvasSlot;
  }
  if (!nodeKey) return 1;
  const m = /excel_gpt_(\d+)/.exec(nodeKey) ?? /enrich_(\d+)/.exec(nodeKey);
  if (m) return Math.min(Math.max(parseInt(m[1], 10), 1), 5);
  return 1;
}

/** Единая папка промтов для всех нод «Работа с GPT». */
export function excelGptPromptStepCode(_slotIndex?: number): string {
  return EXCEL_GPT_STEP_CODE;
}

export function excelGptAttachmentChipTitle(source: ExcelGptInputSource): string {
  const en = labelLang() === "en";
  if (source === "voiceover") return "Voiceover";
  if (source === "upload") return en ? "Upload" : "Загрузка";
  if (source === "image") return en ? "Image" : "Изображение";
  if (source === "hero_refs") return en ? "Refs" : "Рефы";
  if (source === "scene_images") return en ? "Frames" : "Кадры";
  return en ? "Frames" : "Кадры";
}

export function workModeLabel(mode?: ExcelGptWorkMode | null): string {
  const en = labelLang() === "en";
  const found = WORK_MODE_OPTIONS.find((o) => o.value === (mode || "assist"));
  return found?.title ?? (en ? "Participates in the work" : "Участвует в работе");
}

/** Короткий chip на карточке канваса. */
export function workModeChip(mode?: ExcelGptWorkMode | null): string {
  const en = labelLang() === "en";
  const m = mode || "assist";
  if (m === "review") return en ? "Review" : "Проверка";
  if (m === "transform") return en ? "Transform" : "Преобразование";
  return en ? "Assist" : "Участие";
}
