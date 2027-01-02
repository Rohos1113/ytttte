"use client";

/**
 * Пользовательские настройки VIA Studio (`vp-user-prefs`).
 *
 * `via:locale` — источник правды для языка; `vp-user-prefs.lang` всегда
 * синхронизируется с ним (в т.ч. при смене через `setLocale` в i18n).
 * `theme`/`fontScale` и неизвестные поля сохраняются при мерже патча.
 * `useUserPrefs()` читает снимок через `useSyncExternalStore`; на сервере и
 * при гидратации отдаёт дефолт (`ru`, 100%), после — сохранённые значения.
 */

import { useCallback, useMemo, useSyncExternalStore } from "react";

import { DEFAULT_LOCALE, useI18nStore, type Locale } from "@/lib/i18n";

export type Theme = "dark" | "dim";
export type Lang = Locale;
export type FontScale = 100 | 110 | 120;

export type UserPrefs = {
  theme: Theme;
  lang: Lang;
  fontScale: FontScale;
};

export const PREFS_KEY = "vp-user-prefs";
export const PREFS_EVENT = "vp-user-prefs-changed";

export const DEFAULT_PREFS: UserPrefs = { theme: "dark", lang: DEFAULT_LOCALE, fontScale: 100 };

export const THEMES: readonly Theme[] = ["dark", "dim"];
export const LANGS: readonly Lang[] = ["ru", "en"];
export const FONT_SCALES: readonly FontScale[] = [100, 110, 120];

function isTheme(value: unknown): value is Theme {
  return value === "dark" || value === "dim";
}

function isLang(value: unknown): value is Lang {
  return value === "ru" || value === "en";
}

function isFontScale(value: unknown): value is FontScale {
  return value === 100 || value === 110 || value === 120;
}

/** Приводит произвольный объект из localStorage/патча к валидным `UserPrefs`. */
export function normalizePrefs(raw: unknown): UserPrefs {
  const source =
    raw != null && typeof raw === "object" && !Array.isArray(raw)
      ? (raw as Record<string, unknown>)
      : {};
  return {
    theme: isTheme(source.theme) ? source.theme : DEFAULT_PREFS.theme,
    lang: isLang(source.lang) ? source.lang : DEFAULT_PREFS.lang,
    fontScale: isFontScale(source.fontScale) ? source.fontScale : DEFAULT_PREFS.fontScale,
  };
}

function storageAvailable(): boolean {
  return typeof window !== "undefined" && typeof window.localStorage !== "undefined";
}

function readStorageString(): string | null {
  if (!storageAvailable()) return null;
  try {
    return window.localStorage.getItem(PREFS_KEY);
  } catch {
    return null;
  }
}

/** Сырой объект из localStorage (неизвестные поля сохраняем при записи). */
function readRawObject(): Record<string, unknown> {
  const raw = readStorageString();
  if (!raw) return {};
  try {
    const parsed: unknown = JSON.parse(raw);
    return parsed != null && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {};
  } catch {
    return {};
  }
}

let snapshotCache: { raw: string | null; prefs: UserPrefs } | null = null;

/**
 * Текущий снимок prefs. Пока localStorage не менялся, возвращается тот же
 * объект — пригодно для `useSyncExternalStore`.
 */
export function getPrefsSnapshot(): UserPrefs {
  const raw = readStorageString();
  if (snapshotCache && snapshotCache.raw === raw) return snapshotCache.prefs;
  let parsed: unknown = null;
  if (raw) {
    try {
      parsed = JSON.parse(raw);
    } catch {
      parsed = null;
    }
  }
  const prefs = normalizePrefs(parsed);
  snapshotCache = { raw, prefs };
  return prefs;
}

/** Синоним `getPrefsSnapshot()` для не-React кода. */
export function readUserPrefs(): UserPrefs {
  return getPrefsSnapshot();
}

type ZoomRoot = HTMLElement & { style: CSSStyleDeclaration & { zoom?: string } };

function getDocumentRoot(): ZoomRoot | null {
  if (typeof document === "undefined") return null;
  return document.documentElement as ZoomRoot;
}

/**
 * Применяет настройки к DOM: масштаб (`--vp-font-scale`, `fontSize`, `zoom`)
 * и актуальный язык из `via:locale`. Явный `p.lang` переключает язык через
 * `setLocale`, поэтому `vp-user-prefs.lang` и `<html lang>` не расходятся.
 */
export function applyUserPrefs(p: Partial<UserPrefs>): void {
  const root = getDocumentRoot();
  if (!root) return;
  if (isLang(p.lang) && p.lang !== useI18nStore.getState().locale) {
    useI18nStore.getState().setLocale(p.lang);
  }
  const prefs = normalizePrefs({
    ...getPrefsSnapshot(),
    ...p,
    lang: useI18nStore.getState().locale,
  });
  const scale = prefs.fontScale;
  root.style.setProperty("--vp-font-scale", String(scale / 100));
  root.style.fontSize = scale === 100 ? "" : `${scale}%`;
  // большинство размеров в px — масштабируем через zoom (Chromium)
  root.style.zoom = scale === 100 ? "" : String(scale / 100);
  root.lang = prefs.lang;
  root.setAttribute("data-lang", prefs.lang);
}

/* ---------- подписка ---------- */

const listeners = new Set<() => void>();
let windowBound = false;

function notifyListeners(): void {
  snapshotCache = null;
  for (const listener of [...listeners]) {
    try {
      listener();
    } catch {
      /* ошибка одного слушателя не должна ломать остальных */
    }
  }
}

function onStorageEvent(event: StorageEvent): void {
  if (event.key !== null && event.key !== PREFS_KEY) return;
  const stored = getPrefsSnapshot();
  applyUserPrefs({ theme: stored.theme, fontScale: stored.fontScale });
  notifyListeners();
}

function bindWindow(): void {
  if (windowBound || typeof window === "undefined") return;
  window.addEventListener("storage", onStorageEvent);
  windowBound = true;
}

function unbindWindow(): void {
  if (!windowBound || typeof window === "undefined") return;
  window.removeEventListener("storage", onStorageEvent);
  windowBound = false;
}

/** Подписка на изменения prefs (для useSyncExternalStore и слушателей). */
export function subscribeUserPrefs(listener: () => void): () => void {
  listeners.add(listener);
  bindWindow();
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) unbindWindow();
  };
}

/**
 * Мержит патч в `vp-user-prefs`, сохраняет его, применяет к DOM и уведомляет
 * подписчиков. `lang` дополнительно переключает i18n (`via:locale`), не теряя
 * `theme`/`fontScale`/неизвестные поля.
 */
export function updateUserPrefs(patch: Partial<UserPrefs>): UserPrefs {
  const raw = readRawObject();
  const stored = getPrefsSnapshot();

  const cleanPatch: Partial<UserPrefs> = {};
  if (isTheme(patch.theme)) cleanPatch.theme = patch.theme;
  if (isLang(patch.lang)) cleanPatch.lang = patch.lang;
  if (isFontScale(patch.fontScale)) cleanPatch.fontScale = patch.fontScale;

  // Язык всегда синхронизируем с via:locale; при отсутствии lang-патча берём
  // текущую локаль, а не возможно устаревший vp-user-prefs.lang.
  const currentLang: Lang = cleanPatch.lang ?? useI18nStore.getState().locale;
  const next = normalizePrefs({ ...stored, ...cleanPatch, lang: currentLang });
  const toStore: Record<string, unknown> = { ...raw, ...cleanPatch, ...next };

  if (storageAvailable()) {
    try {
      window.localStorage.setItem(PREFS_KEY, JSON.stringify(toStore));
    } catch {
      /* приватный режим/квота — применяем хотя бы в памяти */
    }
  }

  if (cleanPatch.lang && cleanPatch.lang !== useI18nStore.getState().locale) {
    useI18nStore.getState().setLocale(cleanPatch.lang);
  }

  applyUserPrefs({ theme: next.theme, fontScale: next.fontScale });
  notifyListeners();

  if (typeof window !== "undefined") {
    try {
      window.dispatchEvent(new CustomEvent(PREFS_EVENT, { detail: { prefs: next } }));
    } catch {
      /* старые браузеры без CustomEvent — не критично */
    }
  }

  return next;
}

/** Сбрасывает кэш снимка (тесты и код, пишущий в localStorage напрямую). */
export function resetUserPrefsCache(): void {
  snapshotCache = null;
}

const subscribe = (onChange: () => void) => subscribeUserPrefs(onChange);
const getSnapshot = () => getPrefsSnapshot();
// На сервере/при гидратации — дефолт, совпадающий со статическим HTML;
// после гидратации useSyncExternalStore перечитает localStorage.
const getServerSnapshot = () => DEFAULT_PREFS;

/** Текущий язык для подписи переключателей: всегда из i18n (`via:locale`). */
function useCurrentLocale(): Locale {
  return useSyncExternalStore(
    useI18nStore.subscribe,
    () => useI18nStore.getState().locale,
    () => DEFAULT_LOCALE,
  );
}

/**
 * Общий хук пользовательских настроек (`theme`, `lang`, `fontScale`).
 * `setPrefs` мержит патч; смена `lang` мгновенно переключает интерфейс.
 */
export function useUserPrefs(): {
  prefs: UserPrefs;
  setPrefs: (patch: Partial<UserPrefs>) => void;
} {
  const stored = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
  const locale = useCurrentLocale();
  const prefs = useMemo<UserPrefs>(() => ({ ...stored, lang: locale }), [stored, locale]);
  const setPrefs = useCallback((patch: Partial<UserPrefs>) => {
    updateUserPrefs(patch);
  }, []);
  return { prefs, setPrefs };
}
