/**
 * Общие пользовательские настройки VIA Studio (`vp-user-prefs`).
 *
 * Единственный источник правды для `theme`, `lang` и `fontScale`:
 *  - `useUserPrefs()` (hooks/use-user-prefs.ts) читает снимок через useSyncExternalStore;
 *  - `updateUserPrefs(patch)` мержит патч с уже сохранённым объектом (в т.ч. с
 *    неизвестными/будущими полями) — поэтому сохранение языка или шрифта больше
 *    не затирает `theme`;
 *  - `applyUserPrefs(prefs)` применяет язык/масштаб к `document.documentElement`;
 *  - изменение рассылается слушателям и событием `vp-user-prefs-changed`,
 *    а также подхватывается из других вкладок через событие `storage`.
 *
 * Модуль не зависит от React и от i18n-ядра — его можно тестировать в node.
 */

export type Theme = "dark" | "dim";
export type Lang = "ru" | "en";
export type FontScale = 100 | 110 | 120;

export type UserPrefs = {
  theme: Theme;
  lang: Lang;
  fontScale: FontScale;
};

export const PREFS_KEY = "vp-user-prefs";
export const PREFS_EVENT = "vp-user-prefs-changed";

export const DEFAULT_PREFS: UserPrefs = { theme: "dark", lang: "ru", fontScale: 100 };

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

/** Сырой объект из localStorage (может содержать неизвестные поля — их сохраняем). */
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
 * Текущий снимок prefs. Возвращает один и тот же объект, пока не изменился
 * localStorage, — пригодно для `useSyncExternalStore`.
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

function getDocumentRoot(): (HTMLElement & { style: CSSStyleDeclaration & { zoom?: string } }) | null {
  if (typeof document === "undefined") return null;
  return document.documentElement as HTMLElement & { style: CSSStyleDeclaration & { zoom?: string } };
}

/**
 * Применяет prefs к DOM: язык (`<html lang>` + `data-lang`), масштаб шрифта
 * (`--vp-font-scale`, `fontSize`, `zoom`). Безопасно вызывать на сервере/в node.
 */
export function applyUserPrefs(p: Partial<UserPrefs>): void {
  const root = getDocumentRoot();
  if (!root) return;
  const prefs = normalizePrefs({ ...getPrefsSnapshot(), ...p });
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
  applyUserPrefs(stored);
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

/**
 * Подписка на изменения prefs (для useSyncExternalStore и обычных слушателей).
 * Возвращает функцию отписки.
 */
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
 * подписчиков. Неизвестные поля и `theme` сохраняются, если их нет в патче.
 */
export function updateUserPrefs(patch: Partial<UserPrefs>): UserPrefs {
  const raw = readRawObject();
  const stored = getPrefsSnapshot();

  const cleanPatch: Partial<UserPrefs> = {};
  if (isTheme(patch.theme)) cleanPatch.theme = patch.theme;
  if (isLang(patch.lang)) cleanPatch.lang = patch.lang;
  if (isFontScale(patch.fontScale)) cleanPatch.fontScale = patch.fontScale;

  const next = normalizePrefs({ ...stored, ...cleanPatch });
  // сохраняем и неизвестные поля, и валидные известные
  const toStore: Record<string, unknown> = { ...raw, ...cleanPatch, ...next };

  if (storageAvailable()) {
    try {
      window.localStorage.setItem(PREFS_KEY, JSON.stringify(toStore));
    } catch {
      /* приватный режим/квота — применяем хотя бы в памяти */
    }
  }

  applyUserPrefs(next);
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

/** Сбрасывает кэш снимка (нужно тестам и коду, который пишет в localStorage напрямую). */
export function resetUserPrefsCache(): void {
  snapshotCache = null;
}
