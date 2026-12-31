"use client";

/**
 * React-слой i18n VIA Studio: `I18nProvider`, `useT`, `useLang`, `useSetLang`,
 * `useFormat`, `useI18n`.
 *
 * Как это работает:
 *  - Язык хранится в `vp-user-prefs` (общий prefs-стор `useUserPrefs`), поэтому
 *    переключатель в панели пользователя и профиле меняет язык мгновенно и без
 *    перезагрузки; провайдер перерисовывает всё дерево.
 *  - До гидратации язык — `ru` (как в статическом HTML): hydration mismatch
 *    невозможен. `useSyncExternalStore` сам перечитает localStorage после
 *    гидратации; для `en`-пользователя body скрыт CSS-правилом из layout до
 *    момента готовности (`data-i18n-ready`), поэтому вспышки русского нет.
 *  - Провайдер синхронизирует `<html lang>`, `data-lang`, `document.title` и
 *    `meta[name=description]`; `applyUserPrefs` применяет масштаб шрифта.
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  type ReactNode,
} from "react";
import { usePathname } from "next/navigation";

import { useUserPrefs } from "@/hooks/use-user-prefs";
import { applyUserPrefs, readUserPrefs } from "@/lib/user-prefs";

import {
  DEFAULT_LOCALE,
  translate,
  type Locale,
  type MessageVars,
  type Namespace,
  type TFunction,
} from "./index.ts";
import { createFormat, type FormatApi } from "./format.ts";
import { resolvePageMeta } from "./page-meta.ts";

export type I18nContextValue = {
  lang: Locale;
  locale: Locale;
  setLang: (next: Locale) => void;
  setLocale: (next: Locale) => void;
  t: TFunction;
};

const DEFAULT_CONTEXT: I18nContextValue = {
  lang: DEFAULT_LOCALE,
  locale: DEFAULT_LOCALE,
  setLang: () => {},
  setLocale: () => {},
  t: (key, vars) => translate(DEFAULT_LOCALE, key, vars),
};

const I18nContext = createContext<I18nContextValue>(DEFAULT_CONTEXT);

export function I18nProvider({ children }: { children: ReactNode }) {
  const pathname = usePathname() || "/";
  const { prefs, setPrefs } = useUserPrefs();
  const lang: Locale = prefs.lang === "en" ? "en" : "ru";

  const setLang = useCallback(
    (next: Locale) => {
      setPrefs({ lang: next === "en" ? "en" : "ru" });
    },
    [setPrefs],
  );

  // Применяем масштаб шрифта/язык к DOM. Пока стор не догнал сохранённые prefs
  // (первый кадр гидратации en-пользователя), не трогаем DOM: инлайн-скрипт
  // в layout уже выставил lang/data-lang и скрыл body.
  useEffect(() => {
    const stored = readUserPrefs();
    if (prefs.lang !== stored.lang || prefs.fontScale !== stored.fontScale) return;
    applyUserPrefs(prefs);
  }, [prefs]);

  // Синхронизация атрибутов, заголовка и метаданных; здесь же снимаем
  // «загрузочную шторку» для en (data-i18n-ready). Для ru её ставит скрипт.
  useEffect(() => {
    if (typeof document === "undefined") return;
    const stored = readUserPrefs();
    if (lang !== stored.lang) return; // ждём, пока useSyncExternalStore отдаст актуальный снимок
    const root = document.documentElement;
    root.lang = lang;
    root.setAttribute("data-lang", lang);

    const meta = resolvePageMeta(pathname, lang);
    if (meta.title) document.title = meta.title;
    if (meta.description) {
      let tag = document.head.querySelector('meta[name="description"]');
      if (!tag) {
        tag = document.createElement("meta");
        tag.setAttribute("name", "description");
        document.head.appendChild(tag);
      }
      tag.setAttribute("content", meta.description);
    }

    root.setAttribute("data-i18n-ready", "1");

    // App Router после гидратации может вернуть статический <title> из metadata
    // (русский). Держим заголовок вкладки локализованным, пока маршрут/язык те же.
    if (!meta.title) return;
    const title = meta.title;
    const enforceTitle = () => {
      if (document.title !== title) document.title = title;
    };
    enforceTitle();
    const observer = new MutationObserver(enforceTitle);
    observer.observe(document.head, { subtree: true, childList: true, characterData: true });
    return () => observer.disconnect();
  }, [lang, pathname]);

  const t = useMemo<TFunction>(
    () => (key: string, vars?: MessageVars) => translate(lang, key, vars),
    [lang],
  );

  const value = useMemo<I18nContextValue>(
    () => ({ lang, locale: lang, setLang, setLocale: setLang, t }),
    [lang, setLang, t],
  );

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

/** Текущий язык (`"ru"` | `"en"`). */
export function useLang(): Locale {
  return useContext(I18nContext).lang;
}

/** Синоним `useLang()` (совместимость с аудитом/другими потоками). */
export function useLocale(): Locale {
  return useLang();
}

/** Смена языка: пишет в `vp-user-prefs` и перерисовывает дерево без reload. */
export function useSetLang(): (next: Locale) => void {
  return useContext(I18nContext).setLang;
}

export function useSetLocale(): (next: Locale) => void {
  return useSetLang();
}

/**
 * Переводчик. Без аргумента ищет ключ по всему каталогу; с namespace — сначала
 * в своём `en/<namespace>.ts`, затем в общем каталоге.
 */
export function useT(namespace?: Namespace): TFunction {
  const { lang } = useContext(I18nContext);
  return useCallback(
    (key: string, vars?: MessageVars) => translate(lang, key, vars, namespace),
    [lang, namespace],
  );
}

/** Форматтеры чисел/дат/валюты/плюрализации для текущего языка. */
export function useFormat(): FormatApi {
  const lang = useLang();
  return useMemo(() => createFormat(lang), [lang]);
}

/** Всё сразу: `{ lang, locale, setLang, setLocale, t }`. */
export function useI18n(): I18nContextValue {
  return useContext(I18nContext);
}
