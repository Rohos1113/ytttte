/** Каталог голосов 11Labs для ноды «Озвучка» (включая 200 русских голосов ElevenLabs v4). */

import RU_VOICES_DATA from "@/lib/ru-voices.json";
import { readUserPrefs } from "./user-prefs.ts";

function labelLang(): "ru" | "en" {
  try {
    return readUserPrefs().lang === "en" ? "en" : "ru";
  } catch {
    return "ru";
  }
}

/** Массив-прокси: в EN отдаёт английские объекты по индексу, сохраняя длину и методы массива. */
function pickVoiceList(ru: ElevenLabsVoice[], en: ElevenLabsVoice[]): ElevenLabsVoice[] {
  return new Proxy(ru, {
    get(target, prop, receiver) {
      if (labelLang() === "en" && typeof prop === "string" && /^\d+$/.test(prop)) {
        const idx = Number(prop);
        if (idx < en.length) return en[idx];
      }
      return Reflect.get(target, prop, receiver);
    },
  }) as ElevenLabsVoice[];
}

export type ElevenLabsVoice = {
  id: string;
  name: string;
  description: string;
  gender?: "female" | "male";
  index?: number;
  sample_url?: string;
};

const STANDARD_ELEVENLABS_VOICES_RU: ElevenLabsVoice[] = [
  {
    id: "pNInz6obpgDQGcFmaJgB",
    name: "Адам (Adam)",
    description: "глубокий, эпичный голос рассказчика (рекомендуется)",
    gender: "male",
  },
  {
    id: "JBFqnCBsd6RMkjVDRZzb",
    name: "Джордж (George)",
    description: "тёплый, харизматичный сторителлер",
    gender: "male",
  },
  {
    id: "nPczCjzI2devNBz1zQrb",
    name: "Брайан (Brian)",
    description: "бархатный, солидный диктор",
    gender: "male",
  },
  {
    id: "IKne3meq5aSn9XLyUdCD",
    name: "Чарли (Charlie)",
    description: "уверенный, энергичный голос",
    gender: "male",
  },
  {
    id: "TX3LPaxmHKxFdv7VOQHJ",
    name: "Лиам (Liam)",
    description: "молодой, современный голос",
    gender: "male",
  },
  {
    id: "Xb7hH8MSUJpSbSDYk0k2",
    name: "Алиса (Alice)",
    description: "чёткий, выразительный женский голос",
    gender: "female",
  },
  {
    id: "EXAVITQu4vr4xnSDxMaL",
    name: "Сара (Sarah)",
    description: "уверенный, зрелый женский голос",
    gender: "female",
  },
  {
    id: "hpp4J3VqNfWAUOO0d1Us",
    name: "Белла (Bella)",
    description: "тёплый, яркий женский голос",
    gender: "female",
  },
  {
    id: "pFZP5JQG7iQjIQuC4Bku",
    name: "Лили (Lily)",
    description: "бархатный, кинематографичный женский голос",
    gender: "female",
  },
];

const STANDARD_ELEVENLABS_VOICES_EN: ElevenLabsVoice[] = [
  { id: "pNInz6obpgDQGcFmaJgB", name: "Adam", description: "deep, epic narrator voice (recommended)", gender: "male" },
  { id: "JBFqnCBsd6RMkjVDRZzb", name: "George", description: "warm, charismatic storyteller", gender: "male" },
  { id: "nPczCjzI2devNBz1zQrb", name: "Brian", description: "velvet, solid announcer", gender: "male" },
  { id: "IKne3meq5aSn9XLyUdCD", name: "Charlie", description: "confident, energetic voice", gender: "male" },
  { id: "TX3LPaxmHKxFdv7VOQHJ", name: "Liam", description: "young, modern voice", gender: "male" },
  { id: "Xb7hH8MSUJpSbSDYk0k2", name: "Alice", description: "clear, expressive female voice", gender: "female" },
  { id: "EXAVITQu4vr4xnSDxMaL", name: "Sarah", description: "confident, mature female voice", gender: "female" },
  { id: "hpp4J3VqNfWAUOO0d1Us", name: "Bella", description: "warm, bright female voice", gender: "female" },
  { id: "pFZP5JQG7iQjIQuC4Bku", name: "Lily", description: "velvet, cinematic female voice", gender: "female" },
];

export const STANDARD_ELEVENLABS_VOICES: ElevenLabsVoice[] = pickVoiceList(
  STANDARD_ELEVENLABS_VOICES_RU,
  STANDARD_ELEVENLABS_VOICES_EN,
);

type RawRuVoice = {
  id: string;
  index: number;
  name: string;
  description: string;
  gender: "female" | "male";
  sample_url?: string;
};

export const RU_VOICES: ElevenLabsVoice[] = (RU_VOICES_DATA as RawRuVoice[]).map((v) => ({
  id: v.id,
  index: v.index,
  name: v.name,
  description: v.description,
  gender: v.gender,
  sample_url: v.sample_url || `/api/voices/${v.id}/sample`,
}));

export const FEMALE_RU_VOICES: ElevenLabsVoice[] = RU_VOICES.filter((v) => v.gender === "female");
export const MALE_RU_VOICES: ElevenLabsVoice[] = RU_VOICES.filter((v) => v.gender === "male");

export const ELEVENLABS_VOICES: ElevenLabsVoice[] = pickVoiceList(
  [...STANDARD_ELEVENLABS_VOICES_RU, ...RU_VOICES],
  [...STANDARD_ELEVENLABS_VOICES_EN, ...RU_VOICES],
);

export const DEFAULT_ELEVENLABS_VOICE_ID = "pNInz6obpgDQGcFmaJgB";

export function elevenLabsVoiceLabel(v: ElevenLabsVoice): string {
  const prefix = v.index ? `#${v.index} ` : "";
  return `${prefix}${v.name} — ${v.description}`;
}

export function findElevenLabsVoice(id: string | null | undefined): ElevenLabsVoice | undefined {
  if (!id) return undefined;
  const clean = id.trim();
  return ELEVENLABS_VOICES.find((v) => v.id === clean);
}
