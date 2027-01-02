/**
 * EN-подписи узлов графа и слотов промтов для канваса/студии.
 *
 * В графе и шаблонах метки/описания хранятся по-русски (в т.ч. кастомные
 * названия вроде «Тема», «Звуки», «Монтаж»). Здесь только UI-перевод известных
 * дефолтных значений; произвольный текст пользователя и UGC не трогаем.
 * Русский вывод возвращается байт-в-байт.
 */

import { useI18nStore, type Locale } from "./i18n.ts";

/** Метки дефолтного графа, которые не совпадают с `canvas.nodes.*`. */
export const NODE_LABEL_EN: Record<string, string> = {
  "Тема": "Topic",
  "Разбивка": "Breakdown",
  "ИИ-редактор сцен 1 (режиссура)": "AI scene editor 1 (direction)",
  "ИИ-редактор сцен 2 (контроль сцен)": "AI scene editor 2 (scene control)",
  "Звуки": "Sounds",
  "Монтаж": "Montage",
  "GPT: персонажи": "GPT: characters",
  "GPT: мир": "GPT: world",
  "GPT: камера": "GPT: camera",
  "GPT: действие": "GPT: action",
};

/** Описания дефолтного графа и веера scene_design. */
export const NODE_DESCRIPTION_EN: Record<string, string> = {
  "Тема ролика": "Video topic",
  "Сценарий ролика": "Video script",
  "Закадровый текст по кадрам": "Voice-over text per frame",
  "Разбивка на кадры": "Frame breakdown",
  "Режиссура сцен, свет, ракурсы камеры и персонажи":
    "Scene direction, lighting, camera angles, and characters",
  "Генерация референсов героев": "Character reference generation",
  "Генерация референсов предметов": "Generating object references",
  "Режиссура и контроль качества перед промтами картинок":
    "Direction and quality control before image prompts",
  "Генерация image-prompt'ов": "Generating image prompts",
  "Генерация изображений": "Image generation",
  "Генерация animation-prompt'ов": "Generating animation prompts",
  "Генерация клипов (Veo 8с; fallback Kling 5с)":
    "Clip generation (Veo 8s; fallback Kling 5s)",
  "GPT: метки звуков сопровождения по таймлайну":
    "GPT: soundtrack sound cues on the timeline",
  "Создание SFX (11Labs API / локальный синтез)":
    "SFX creation (11Labs API / local synthesis)",
  "FFmpeg финальный mp4": "FFmpeg final mp4",
  "Публикация на 5 площадок": "Publishing to 5 platforms",
  "Реестр персонажей и вариации": "Character registry and variations",
  "Локации и зоны из locations_seed": "Locations and zones from locations_seed",
  "Планы/ракурсы/движение (каталог наборов)":
    "Shot sizes/angles/movement (set catalog)",
  "Драматургия, границы сцен, цепи действий":
    "Dramaturgy, scene boundaries, action chains",
};

/** UI-названия слотов промтов (тела промтов не входят и не переводятся). */
export const PROMPT_TITLE_EN: Record<string, string> = {
  "Промт сценария": "Script prompt",
  "Промт закадрового текста": "Voice-over prompt",
  "Промт разбивки": "Breakdown prompt",
  "Промт персонажа": "Character prompt",
  "Стиль персонажа": "Character style",
  "Промт предмета": "Item prompt",
  "Промт режиссера": "Director prompt",
  "Промт картинок": "Image prompt",
  "Промт анимации": "Animation prompt",
  "Промт агента": "Agent prompt",
  "Промт сборщика": "Assembler prompt",
  "Промт музыки": "Music prompt",
  "Настройки ноды": "Node settings",
  "Excel таблица": "Excel sheet",
  "Текст для GPT": "Text for GPT",
  "Тема ролика": "Video topic",
  "Текст промта: формат аватара": "Prompt text: avatar format",
  "Текст промта: стиль аватара": "Prompt text: avatar style",
  "Текст промта: предмет": "Prompt text: item",
};

/** Подписи-описания слотов промтов (только UI, не содержимое промтов). */
export const PROMPT_DESCRIPTION_EN: Record<string, string> = {
  "05_excel_gpt/sd_<агент>.md — файл подставляется по ноде":
    "05_excel_gpt/sd_<agent>.md — file substituted per node",
  "prompts/10_music — инструкция для GPT по созданию промпта Suno":
    "prompts/10_music — instructions for GPT on creating a Suno prompt",
};

/** EN-каталог нод (эталон — main `NODE_CATALOG_EN`): метки и описания по умолчанию. */
export const NODE_CATALOG_EN: Record<string, { label: string; description: string }> = {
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

const SD_AGENT_UI_EN: Record<string, string> = {
  скелет: "skeleton",
  персонажи: "characters",
  мир: "world",
  стиль: "style",
  камера: "camera",
  действие: "action",
  сборка: "assembly",
};

function resolveLocale(localeOverride?: Locale): Locale {
  return localeOverride ?? useI18nStore.getState().locale;
}

export function localizeNodeLabel(
  label: string | null | undefined,
  localeOverride?: Locale,
): string {
  const trimmed = (label ?? "").trim();
  if (!trimmed || resolveLocale(localeOverride) !== "en") return trimmed;
  return NODE_LABEL_EN[trimmed] ?? trimmed;
}

export function localizeNodeDescription(
  description: string | null | undefined,
  localeOverride?: Locale,
): string {
  const trimmed = (description ?? "").trim();
  if (!trimmed || resolveLocale(localeOverride) !== "en") return trimmed;
  return NODE_DESCRIPTION_EN[trimmed] ?? trimmed;
}

export function localizePromptTitle(
  title: string | null | undefined,
  localeOverride?: Locale,
): string {
  const trimmed = (title ?? "").trim();
  if (!trimmed || resolveLocale(localeOverride) !== "en") return trimmed;
  const mapped = PROMPT_TITLE_EN[trimmed];
  if (mapped) return mapped;
  // «Промт: скелет» → «Prompt: skeleton» (динамические заголовки SD-агентов).
  const sd = /^Промт:\s*(.+)$/.exec(trimmed);
  if (sd) return `Prompt: ${SD_AGENT_UI_EN[sd[1].trim()] ?? sd[1].trim()}`;
  return trimmed;
}

export function localizePromptDescription(
  description: string | null | undefined,
  localeOverride?: Locale,
): string {
  const trimmed = (description ?? "").trim();
  if (!trimmed || resolveLocale(localeOverride) !== "en") return trimmed;
  return PROMPT_DESCRIPTION_EN[trimmed] ?? trimmed;
}

/**
 * Заголовок слота уже несёт префикс «Промт»/«Prompt» или является известным
 * дефолтным названием — такой слот в строке настроек показываем как есть,
 * без дополнительного «Промт: …».
 */
export function isDefaultPromptTitle(title: string): boolean {
  const trimmed = title.trim();
  return (
    trimmed.startsWith("Промт") ||
    trimmed.startsWith("Prompt") ||
    Object.prototype.hasOwnProperty.call(PROMPT_TITLE_EN, trimmed) ||
    /^Промт:\s*/.test(trimmed)
  );
}
