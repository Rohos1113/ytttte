/**
 * Заголовки/описания страниц для `document.title` и `meta[name=description]`.
 *
 * Статический экспорт (`output: "export"`) отдаёт русские `metadata` из
 * `app/**\/page.tsx` как fallback; провайдер после гидратации подставляет
 * английские значения для `en`. Для неизвестных маршрутов — заголовок layout.
 */

import type { Locale } from "./core.ts";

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
