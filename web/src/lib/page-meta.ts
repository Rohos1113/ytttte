"use client";

/**
 * Заголовки/описания страниц для `document.title` и `meta[name=description]`.
 *
 * Статический экспорт (`output: "export"`) отдаёт русские `metadata` из
 * `app/**\/page.tsx` как fallback; `PageMetaSync` после гидратации подставляет
 * значения текущей локали (en/ru) и следит, чтобы Next.js не вернул статический
 * русский `<title>` при клиентской навигации.
 */

import { useEffect } from "react";
import { usePathname } from "next/navigation";

import { useTranslation, type Locale } from "./i18n";

export type PageMeta = { title: string; description: string };

const LAYOUT: Record<Locale, PageMeta> = {
  ru: {
    title: "VIA - видеостудия",
    description: "Нейросетевая видеостудия VIA: план → сценарий → видео → озвучка → публикация",
  },
  en: {
    title: "VIA - video studio",
    description: "VIA neural video studio: plan → script → video → voiceover → publishing",
  },
};

const PAGES: Record<string, Record<Locale, PageMeta>> = {
  "/": LAYOUT,
  "/home": {
    ru: { title: "VIA — контент-завод для видео", description: LAYOUT.ru.description },
    en: { title: "VIA — content factory for video", description: LAYOUT.en.description },
  },
  "/profile": {
    ru: { title: "Профиль · VIA", description: LAYOUT.ru.description },
    en: { title: "Profile · VIA", description: LAYOUT.en.description },
  },
  "/login": {
    ru: { title: "Вход — VIA", description: LAYOUT.ru.description },
    en: { title: "Log in — VIA", description: LAYOUT.en.description },
  },
  "/register": {
    ru: { title: "Регистрация — VIA", description: LAYOUT.ru.description },
    en: { title: "Sign up — VIA", description: LAYOUT.en.description },
  },
  "/forgot-password": {
    ru: { title: "Восстановление пароля — VIA", description: LAYOUT.ru.description },
    en: { title: "Password recovery — VIA", description: LAYOUT.en.description },
  },
  "/reset-password": {
    ru: { title: "Новый пароль — VIA", description: LAYOUT.ru.description },
    en: { title: "New password — VIA", description: LAYOUT.en.description },
  },
  "/verify-email": {
    ru: { title: "Подтверждение email — VIA", description: LAYOUT.ru.description },
    en: { title: "Email verification — VIA", description: LAYOUT.en.description },
  },
  "/orchestrator": {
    ru: { title: "ИИ-агент · VIA", description: LAYOUT.ru.description },
    en: { title: "AI agent · VIA", description: LAYOUT.en.description },
  },
  "/orchestrator/reports": {
    ru: { title: "Отчёты ИИ-агента · VIA", description: LAYOUT.ru.description },
    en: { title: "AI agent reports · VIA", description: LAYOUT.en.description },
  },
  "/admin": {
    ru: {
      title: "VIA — Админ-панель",
      description: "Метрики, пользователи, генерации, запросы, начисления и подписки",
    },
    en: {
      title: "VIA — Admin panel",
      description: "Metrics, users, generations, requests, charges and subscriptions",
    },
  },
};

function normalizePath(pathname: string): string {
  if (!pathname) return "/";
  const clean = pathname.split("?")[0].split("#")[0];
  if (clean.length > 1 && clean.endsWith("/")) return clean.replace(/\/+$/, "");
  return clean || "/";
}

/** Метаданные для маршрута и локали; неизвестный маршрут → заголовок layout. */
export function resolvePageMeta(pathname: string, locale: Locale): PageMeta {
  const path = normalizePath(pathname);
  return PAGES[path]?.[locale] ?? LAYOUT[locale];
}

/**
 * Синхронизирует `document.title` и `meta[name=description]` с локалью и
 * маршрутом. Рендерит `null`; на сервере/первом рендере остаётся статический
 * русский title, после гидратации подставляется актуальная локаль.
 */
export function PageMetaSync() {
  const pathname = usePathname();
  const { locale } = useTranslation();

  useEffect(() => {
    if (typeof document === "undefined") return;
    const meta = resolvePageMeta(pathname || "/", locale);

    const apply = () => {
      if (document.title !== meta.title) document.title = meta.title;
      // Статический экспорт кладёт RU-description в <head>; при загрузке сразу
      // на EN наш тег может появиться раньше статического. Оставляем ровно один
      // description-тег, чтобы в <head> не копились RU+EN дубли.
      const tags = Array.from(
        document.head.querySelectorAll<HTMLMetaElement>('meta[name="description"]'),
      );
      let tag = tags.shift();
      if (!tag) {
        tag = document.createElement("meta");
        tag.setAttribute("name", "description");
        document.head.appendChild(tag);
      }
      for (const extra of tags) extra.remove();
      if (tag.getAttribute("content") !== meta.description) {
        tag.setAttribute("content", meta.description);
      }
    };

    apply();
    // Next.js может вернуть статический русский <title> при навигации —
    // возвращаем локальный заголовок, не создавая новых наблюдателей.
    const observer = new MutationObserver(apply);
    observer.observe(document.head, { childList: true, subtree: true, characterData: true });
    return () => observer.disconnect();
  }, [pathname, locale]);

  return null;
}
