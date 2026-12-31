/**
 * Публичный вход i18n-ядра (без React).
 *
 * Здесь импортируются ВСЕ namespace-словари `en/*` и склеиваются в один
 * каталог. Другим переводчикам не нужно трогать этот файл: достаточно
 * дописывать ключи в свой `en/<namespace>.ts`.
 *
 * Использование в компонентах:
 *   const t = useT();            // любой namespace, глобальный каталог
 *   const t = useT("canvas");    // сначала свой namespace, затем общий каталог
 *   t("Было {n}", { n: 3 });     // «Was 3» / «Было 3»
 *
 * Использование вне React (утилиты, document.title):
 *   translate(locale, "Было {n}", { n: 3 })
 */

import {
  DEFAULT_LOCALE,
  interpolate,
  mergeMessages,
  translateWith,
  type Locale,
  type MessageVars,
  type Messages,
  type TFunction,
} from "./core.ts";

import enAdmin from "./en/admin.ts";
import enBilling from "./en/billing.ts";
import enCanvas from "./en/canvas.ts";
import enCanvasResults from "./en/canvas-results.ts";
import enCatalog from "./en/catalog.ts";
import enGpt from "./en/gpt.ts";
import enHome from "./en/home.ts";
import enMisc from "./en/misc.ts";
import enOrchExtra from "./en/orch-extra.ts";
import enOrchestrator from "./en/orchestrator.ts";
import enOutsee from "./en/outsee.ts";
import enProfile from "./en/profile.ts";
import enPrompts from "./en/prompts.ts";
import enShell from "./en/shell.ts";
import enSidebar from "./en/sidebar.ts";
import enStudio from "./en/studio.ts";
import enStudioExtra from "./en/studio-extra.ts";

/**
 * Порядок важен только при совпадении ключа: первым идёт `misc` (общие
 * строки), поэтому общий перевод побеждает. Конфликты ловит unit-тест
 * (`src/lib/i18n.test.ts`), а не рантайм.
 */
export const NAMESPACES = [
  "misc",
  "shell",
  "sidebar",
  "home",
  "profile",
  "canvas",
  "studio",
  "orchestrator",
  "admin",
  "billing",
  "outsee",
  "prompts",
  "canvas-results",
  "orch-extra",
  "studio-extra",
  "gpt",
  "catalog",
] as const;

export type Namespace = (typeof NAMESPACES)[number];

export const EN_BY_NAMESPACE: Record<Namespace, Messages> = {
  misc: enMisc,
  shell: enShell,
  sidebar: enSidebar,
  home: enHome,
  profile: enProfile,
  canvas: enCanvas,
  studio: enStudio,
  orchestrator: enOrchestrator,
  admin: enAdmin,
  billing: enBilling,
  outsee: enOutsee,
  prompts: enPrompts,
  "canvas-results": enCanvasResults,
  "orch-extra": enOrchExtra,
  "studio-extra": enStudioExtra,
  gpt: enGpt,
  catalog: enCatalog,
};

const merged = mergeMessages(
  NAMESPACES.map((namespace) => ({ namespace, messages: EN_BY_NAMESPACE[namespace] })),
);

/** Склеенный английский каталог (ключ = русский исходный текст). */
export const EN_MESSAGES: Messages = merged.messages;
/** Конфликты между namespace-файлами; пустой массив — норма. */
export const EN_CONFLICTS = merged.conflicts;
/** Диагностика: в каких namespace встретился ключ. */
export const EN_KEY_SOURCES = merged.sources;

/**
 * Перевод строки. `ru` — ключ как есть (русский источник истины);
 * `en` — перевод из словаря, иначе fallback на русский ключ.
 */
export function translate(
  locale: Locale,
  key: string,
  vars?: MessageVars,
  namespace?: Namespace,
): string {
  if (locale === "ru") return interpolate(key, vars);
  if (namespace) {
    const dict = EN_BY_NAMESPACE[namespace];
    if (dict && key in dict) return interpolate(dict[key], vars);
  }
  return translateWith("en", key, vars, EN_MESSAGES);
}

/** Короткий алиас для не-React кода. */
export const t: TFunction = (key, vars) => translate(DEFAULT_LOCALE, key, vars);

/**
 * Есть ли английский перевод ключа (для аудита/тестов).
 * Без namespace проверяется общий каталог; с namespace — только этот
 * namespace (в рантайме `translate` затем ещё падает в общий каталог).
 */
export function hasTranslation(locale: Locale, key: string, namespace?: Namespace): boolean {
  if (locale === "ru") return true;
  if (namespace) return key in EN_BY_NAMESPACE[namespace];
  return key in EN_MESSAGES;
}

export { interpolate, mergeMessages, placeholderNames, normalizeLocale, isLocale, DEFAULT_LOCALE, LOCALES } from "./core.ts";
export type { Locale, MessageVars, Messages, TFunction } from "./core.ts";
