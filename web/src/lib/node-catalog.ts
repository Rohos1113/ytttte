/**
 * Канонический список типов нод пайплайна и их метаданные (label, icon-key,
 * категория, цвет акцента). Используется и в палитре, и в кастом-нодах.
 */

import type { NodeType } from "./types";
import { readUserPrefs } from "./user-prefs.ts";

/** Текущий язык интерфейса для не-React хелперов каталога (RU по умолчанию). */
function catalogLang(): "ru" | "en" {
  try {
    return readUserPrefs().lang === "en" ? "en" : "ru";
  } catch {
    return "ru";
  }
}

export type NodeCategory =
  | "planning"
  | "objects"
  | "enrich"
  | "media"
  | "audio"
  | "assembly"
  | "publish"
  | "hitl";

const NODE_CATEGORY_LABELS_RU: Record<NodeCategory, string> = {
  planning: "Планирование",
  objects: "Герои и предметы",
  enrich: "ИИ-редактор сцен",
  media: "Медиа",
  audio: "Аудио",
  assembly: "Сборка",
  publish: "Публикация",
  hitl: "Проверки",
};

const NODE_CATEGORY_LABELS_EN: Record<NodeCategory, string> = {
  planning: "Planning",
  objects: "Characters & Items",
  enrich: "AI Scene Editor",
  media: "Media",
  audio: "Audio",
  assembly: "Assembly",
  publish: "Publishing",
  hitl: "Reviews",
};

function nodeCategoryLabel(cat: NodeCategory): string {
  return catalogLang() === "en"
    ? NODE_CATEGORY_LABELS_EN[cat] ?? cat
    : NODE_CATEGORY_LABELS_RU[cat] ?? cat;
}

/**
 * Человеческие подписи категорий для палитры (optgroup).
 * Геттеры читают текущий язык в момент обращения, поэтому существующие
 * места рендера (`NODE_CATEGORY_LABELS[cat]`, `Object.entries`) получают EN.
 */
export const NODE_CATEGORY_LABELS: Record<NodeCategory, string> = {
  get planning() { return nodeCategoryLabel("planning"); },
  get objects() { return nodeCategoryLabel("objects"); },
  get enrich() { return nodeCategoryLabel("enrich"); },
  get media() { return nodeCategoryLabel("media"); },
  get audio() { return nodeCategoryLabel("audio"); },
  get assembly() { return nodeCategoryLabel("assembly"); },
  get publish() { return nodeCategoryLabel("publish"); },
  get hitl() { return nodeCategoryLabel("hitl"); },
};

/** Порядок категорий в палитре. */
export const NODE_CATEGORY_ORDER: NodeCategory[] = [
  "planning",
  "objects",
  "enrich",
  "media",
  "audio",
  "assembly",
  "publish",
  "hitl",
];

export interface NodeSpec {
  type: NodeType;
  label: string;
  description: string;
  category: NodeCategory;
  accent: string; // hsl tuple для левого бордера
  iconKey:
    | "plan" | "script" | "split" | "user-round" | "package"
    | "wand" | "image" | "film" | "audio-waveform"
    | "scissors" | "send" | "check-square" | "sparkles" | "music" | "menu";
}

/** Canvas-only image nodes with their own runner (not a stage-step). */
export const LIGHT_IMAGE_NODE_TYPES = new Set(["locations_light", "images_light"]);

export function isLightImageNodeType(nodeType: string): boolean {
  return LIGHT_IMAGE_NODE_TYPES.has(nodeType);
}

export const NODE_CATALOG: Record<string, NodeSpec> = {
  /* Canon C palette: Idea→Script→Scenes→Frames→Motion→Edit→Export */
  excel_feed: {
    type: "excel_feed",
    label: "Пакет тем",
    description: "Загрузка списка тем и связки к нодам «План» для массовой генерации.",
    category: "planning",
    accent: "88 70% 52%",
    iconKey: "plan",
  },
  storage: {
    type: "storage",
    label: "Хранилище",
    description:
      "Принимает все файлы со входящих стрелок (и загрузку). Своя папка на каждую ноду.",
    category: "objects",
    accent: "200 55% 55%",
    iconKey: "package",
  },
  style_extract: {
    type: "style_extract",
    label: "Разбор стиля",
    description:
      "Агент разбора референсных роликов: рисовка, озвучка, монтаж, повествование → паспорт стиля. Лимит LLM-вызовов и оценка цены до запуска.",
    category: "planning",
    accent: "285 60% 62%",
    iconKey: "sparkles",
  },
  shot_menu: {
    type: "shot_menu",
    label: "Меню съёмки",
    description:
      "Нода-меню: горизонтальная лента ячеек закадра и шотов. Строки — поля БД (действие, камера, SET, промты…). Соседний VO не склеивается.",
    category: "planning",
    accent: "190 70% 55%",
    iconKey: "menu",
  },
  topic: {
    type: "topic",
    label: "Тема ролика",
    description: "Тема задаёт направление всего ролика.",
    category: "planning",
    accent: "25 45% 72%",
    iconKey: "plan",
  },
  plan: {
    type: "plan",
    label: "Сценарий",
    description: "Концепт ролика: тема, аудитория, цепляющий хук.",
    category: "planning",
    accent: "25 45% 72%",
    iconKey: "plan",
  },
  script: {
    type: "script",
    label: "Закадровый текст",
    description: "Закадровый текст под хронометраж ролика (темп ~14 зн/сек).",
    category: "planning",
    accent: "190 70% 55%",
    iconKey: "script",
  },
  split: {
    type: "split",
    label: "Разбивка",
    description: "Кадровая раскадровка (длительность кадров 2–4 сек).",
    category: "planning",
    accent: "200 65% 58%",
    iconKey: "split",
  },
  scene_design: {
    type: "scene_design",
    label: "Сцены (агенты)",
    description:
      "Дизайн сцен: комплексная генерация персонажей, локаций, стиля, камеры и действий.",
    category: "planning",
    accent: "175 60% 55%",
    iconKey: "sparkles",
  },
  sd_agent: {
    type: "sd_agent",
    label: "GPT-агент сцен",
    description:
      "Работа с GPT: категорийный агент дизайна сцен (data.agent: characters/world/style/camera/action). Свой промт prompts/scene_design/<агент>.md — кнопка GPT на ноде. 5 нод веера работают параллельно, ▶ на ноде — перезапуск только этого агента.",
    category: "planning",
    accent: "270 55% 64%",
    iconKey: "sparkles",
  },
  sd_assemble: {
    type: "sd_assemble",
    label: "GPT-сборка сцен",
    description:
      "Работа с GPT: финальный агент-сборщик (промт prompts/scene_design/assemble.md): staging-ячейки агентов → scene_registry + атрибуты кадров. Перезапуск не трогает чекпоинты агентов.",
    category: "planning",
    accent: "270 55% 64%",
    iconKey: "sparkles",
  },
  locations: {
    type: "locations",
    label: "Локации — изображения",
    description: "Генерация референсных изображений локаций.",
    category: "media",
    accent: "160 40% 55%",
    iconKey: "image",
  },
  backgrounds: {
    type: "backgrounds",
    label: "Фоны",
    description:
      "PNG локаций по карточкам «Фоны»: рисуются до кадров, чтобы каждый кадр строился от готового фона.",
    category: "media",
    accent: "160 40% 55%",
    iconKey: "image",
  },
  locations_light: {
    type: "locations_light",
    label: "Локации со светом",
    description:
      "Локация со светом и эффектами: базовый референс + актуальный профиль света. Базовое изображение не меняется.",
    category: "media",
    accent: "38 80% 58%",
    iconKey: "image",
  },
  images_light: {
    type: "images_light",
    label: "Кадры со светом",
    description:
      "Готовый кадр + актуальная локация со светом → тот же кадр с тем же светом и эффектами. Композиция не меняется.",
    category: "media",
    accent: "38 80% 58%",
    iconKey: "image",
  },
  hero: {
    type: "hero",
    label: "Персонажи",
    description: "Reference-картинки героев (Nano Banana 2).",
    category: "objects",
    accent: "195 75% 58%",
    iconKey: "user-round",
  },
  items: {
    type: "items",
    label: "Предметы",
    description: "Reference-картинки повторяющихся предметов.",
    category: "objects",
    accent: "195 75% 58%",
    iconKey: "package",
  },
  excel_gpt: {
    type: "excel_gpt",
    label: "ИИ-редактор сцен",
    description:
      "ИИ-редактор сцен: роли, файлы со стрелок, сверка с диском. API без браузера. Пульт — меню V.",
    category: "enrich",
    accent: "270 55% 64%",
    iconKey: "sparkles",
  },
  image_prompts: {
    type: "image_prompts",
    label: "Промты картинок",
    description: "Генерация image-prompt'ов для каждого кадра.",
    category: "media",
    accent: "270 50% 62%",
    iconKey: "wand",
  },
  images: {
    type: "images",
    label: "Картинки",
    description: "Генерация изображений в VIA Render.",
    category: "media",
    accent: "270 50% 62%",
    iconKey: "image",
  },
  animation_prompts: {
    type: "animation_prompts",
    label: "Промты анимации",
    description: "Промты анимации через ChatGPT (по кадрам).",
    category: "media",
    accent: "88 80% 55%",
    iconKey: "wand",
  },
  videos: {
    type: "videos",
    label: "Видео",
    description: "Генерация 8-сек клипов из картинок.",
    category: "media",
    accent: "88 80% 55%",
    iconKey: "film",
  },
  music: {
    type: "music",
    label: "Музыка",
    description: "Фоновая музыка через GPT + Suno.",
    category: "audio",
    accent: "300 55% 62%",
    iconKey: "music",
  },
  sfx_plan: {
    type: "sfx_plan",
    label: "План звуков",
    description:
      "GPT-агент: метки звуков сопровождения по таймлайну (время, вид, промт, громкость).",
    category: "audio",
    accent: "340 60% 60%",
    iconKey: "audio-waveform",
  },
  sfx_gen: {
    type: "sfx_gen",
    label: "Звуки (SFX)",
    description:
      "Создание звуков сопровождения по плану: 11Labs SFX API или локальный синтез; микс в сборке.",
    category: "audio",
    accent: "340 60% 60%",
    iconKey: "audio-waveform",
  },
  audio: {
    type: "audio",
    label: "Озвучка",
    description: "ElevenLabs TTS + Whisper-субтитры.",
    category: "audio",
    accent: "320 60% 62%",
    iconKey: "audio-waveform",
  },
  assemble: {
    type: "assemble",
    label: "Сборка",
    description: "FFmpeg: видео + аудио + субтитры → mp4.",
    category: "assembly",
    accent: "35 90% 56%",
    iconKey: "scissors",
  },
  publish: {
    type: "publish",
    label: "Публикация",
    description: "TikTok / YT Shorts / IG Reels / VK / Likee.",
    category: "publish",
    accent: "0 72% 58%",
    iconKey: "send",
  },
  hitl_hero: {
    type: "hitl_hero",
    label: "Проверка персонажей",
    description: "Одобрение референсов героев.",
    category: "hitl",
    accent: "0 0% 58%",
    iconKey: "check-square",
  },
  hitl_images: {
    type: "hitl_images",
    label: "Проверка картинок",
    description: "Одобрение всех картинок кадров.",
    category: "hitl",
    accent: "0 0% 58%",
    iconKey: "check-square",
  },
  hitl_videos: {
    type: "hitl_videos",
    label: "Проверка видео",
    description: "Одобрение всех клипов.",
    category: "hitl",
    accent: "0 0% 58%",
    iconKey: "check-square",
  },
  hitl_final: {
    type: "hitl_final",
    label: "Проверка финала",
    description: "Одобрение финального ролика.",
    category: "hitl",
    accent: "0 0% 58%",
    iconKey: "check-square",
  },
  hitl_style: {
    type: "hitl_style",
    label: "Проверка стиля",
    description:
      "Утверждение паспорта стиля: правка полей, подтверждение → блоки промптов, пресет и style lock записываются в Studio.",
    category: "hitl",
    accent: "285 45% 58%",
    iconKey: "check-square",
  },
};

/** Имена категорийных агентов scene_design (data.sd_agent → по-русски). */
const SD_AGENT_LABELS_RU: Record<string, string> = {
  skeleton: "скелет",
  characters: "персонажи",
  world: "мир",
  style: "стиль",
  camera: "камера",
  action: "действие",
  assemble: "сборка",
};

const SD_AGENT_LABELS_EN: Record<string, string> = {
  skeleton: "skeleton",
  characters: "characters",
  world: "world",
  style: "style",
  camera: "camera",
  action: "action",
  assemble: "assembly",
};

export const SD_AGENT_LABELS: Record<string, string> = {
  get skeleton() { return catalogLang() === "en" ? SD_AGENT_LABELS_EN.skeleton : SD_AGENT_LABELS_RU.skeleton; },
  get characters() { return catalogLang() === "en" ? SD_AGENT_LABELS_EN.characters : SD_AGENT_LABELS_RU.characters; },
  get world() { return catalogLang() === "en" ? SD_AGENT_LABELS_EN.world : SD_AGENT_LABELS_RU.world; },
  get style() { return catalogLang() === "en" ? SD_AGENT_LABELS_EN.style : SD_AGENT_LABELS_RU.style; },
  get camera() { return catalogLang() === "en" ? SD_AGENT_LABELS_EN.camera : SD_AGENT_LABELS_RU.camera; },
  get action() { return catalogLang() === "en" ? SD_AGENT_LABELS_EN.action : SD_AGENT_LABELS_RU.action; },
  get assemble() { return catalogLang() === "en" ? SD_AGENT_LABELS_EN.assemble : SD_AGENT_LABELS_RU.assemble; },
};

/** Английские label/description каталога (RU-тексты остаются в NODE_CATALOG). */
const NODE_CATALOG_EN: Record<string, { label: string; description: string }> = {
  excel_feed: {
    label: "Topic Package",
    description: "Load a list of topics and link them to Plan nodes for batch generation.",
  },
  storage: {
    label: "Storage",
    description: "Receives all files from incoming arrows (and uploads). Each node has its own folder.",
  },
  style_extract: {
    label: "Style Breakdown",
    description:
      "Reference-video analysis agent: visuals, voice-over, editing, narrative → style passport. LLM call limit and cost estimate before launch.",
  },
  shot_menu: {
    label: "Shot Menu",
    description:
      "Menu node: horizontal strip of cells for voice-over and shots. Rows are DB fields (action, camera, SET, prompts…). Adjacent VO cells are not merged.",
  },
  topic: {
    label: "Video Topic",
    description: "The topic sets the direction of the entire video.",
  },
  plan: {
    label: "Script",
    description: "Video concept: topic, audience, attention-grabbing hook.",
  },
  script: {
    label: "Voice-over",
    description: "Voice-over script timed to the video (pace ~14 chars/sec).",
  },
  split: {
    label: "Breakdown",
    description: "Shot-by-shot storyboard (2–4 sec shot durations).",
  },
  scene_design: {
    label: "Scenes (agents)",
    description: "Scene design: comprehensive generation of characters, locations, style, camera, and action.",
  },
  sd_agent: {
    label: "Scene GPT Agent",
    description:
      "GPT work: category scene-design agent (data.agent: characters/world/style/camera/action). Its own prompt prompts/scene_design/<agent>.md — GPT button on the node. Five fan nodes run in parallel; ▶ on a node restarts only that agent.",
  },
  sd_assemble: {
    label: "Scene GPT Assembly",
    description:
      "GPT work: final assembly agent (prompt prompts/scene_design/assemble.md): agent staging cells → scene_registry + frame attributes. Restart does not touch agent checkpoints.",
  },
  locations: {
    label: "Locations — Images",
    description: "Generate reference images of locations.",
  },
  backgrounds: {
    label: "Backgrounds",
    description:
      "PNG locations for the “Backgrounds” cards: rendered before shots so each shot is built from a finished background.",
  },
  locations_light: {
    label: "Locations with Light",
    description:
      "Location with light and effects: base reference + current light profile. The base image does not change.",
  },
  images_light: {
    label: "Shots with Light",
    description:
      "Finished shot + current location with light → the same shot with the same light and effects. Composition does not change.",
  },
  hero: {
    label: "Characters",
    description: "Reference images for heroes (Nano Banana 2).",
  },
  items: {
    label: "Items",
    description: "Reference images for recurring items.",
  },
  excel_gpt: {
    label: "AI scene editor",
    description:
      "AI scene editor: roles, files from arrows, disk reconciliation. API without a browser. Control panel in the V menu.",
  },
  image_prompts: {
    label: "Image Prompts",
    description: "Generate image prompts for each shot.",
  },
  images: {
    label: "Images",
    description: "Generate images in VIA Render.",
  },
  animation_prompts: {
    label: "Animation Prompts",
    description: "Animation prompts via ChatGPT (per shot).",
  },
  videos: {
    label: "Videos",
    description: "Generate 8-second clips from images.",
  },
  music: {
    label: "Music",
    description: "Background music via GPT + Suno.",
  },
  sfx_plan: {
    label: "Sound Plan",
    description: "GPT agent: sound-effect markers along the timeline (time, type, prompt, volume).",
  },
  sfx_gen: {
    label: "Sound Effects (SFX)",
    description:
      "Create sound effects from the plan: 11Labs SFX API or local synthesis; mixed during assembly.",
  },
  audio: {
    label: "Voice-over",
    description: "ElevenLabs TTS + Whisper subtitles.",
  },
  assemble: {
    label: "Assembly",
    description: "FFmpeg: video + audio + subtitles → mp4.",
  },
  publish: {
    label: "Publishing",
    description: "TikTok / YT Shorts / IG Reels / VK / Likee.",
  },
  hitl_hero: {
    label: "Character Review",
    description: "Approve hero reference images.",
  },
  hitl_images: {
    label: "Image Review",
    description: "Approve all shot images.",
  },
  hitl_videos: {
    label: "Video Review",
    description: "Approve all clips.",
  },
  hitl_final: {
    label: "Final Review",
    description: "Approve the final video.",
  },
  hitl_style: {
    label: "Style Review",
    description:
      "Approve the style passport: edit fields, confirm → prompt blocks, preset, and style lock are saved to Studio.",
  },
};

export function formatNodeTypeLabel(type: string): string {
  const spec = NODE_CATALOG[type];
  if (spec) {
    if (catalogLang() === "en") return NODE_CATALOG_EN[type]?.label ?? spec.label;
    return spec.label;
  }
  if (catalogLang() === "en") {
    return type
      .replace(/_/g, " ")
      .replace(/\b\w/g, (c) => c.toUpperCase())
      .replace(/\bHitl\b/gi, "Review")
      .replace(/\bGpt\b/gi, "GPT");
  }
  return type
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase())
    .replace(/\bHitl\b/gi, "Проверка")
    .replace(/\bGpt\b/gi, "GPT");
}

export function getNodeSpec(type: string): NodeSpec {
  const base = NODE_CATALOG[type];
  if (base) {
    if (catalogLang() === "en") {
      const en = NODE_CATALOG_EN[type];
      if (en) return { ...base, label: en.label, description: en.description };
    }
    return base;
  }
  return {
    type,
    label: formatNodeTypeLabel(type),
    description: "",
    category: "planning",
    accent: "0 0% 55%",
    iconKey: "plan",
  };
}
