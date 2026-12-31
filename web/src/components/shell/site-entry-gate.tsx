"use client";

import { useEffect, useState } from "react";

/**
 * Вход на сайт начинается с лендинга, а не со студии.
 *
 * В main это делает сервер (SITE_AUTH_REQUIRED=1 + app/web/access.py): анонимному
 * посетителю отдаётся лендинг, студия — только после входа. В этом бэкенде такого
 * гейта пока нет, поэтому проверяем на клиенте: если вход требуется, а сессии нет,
 * уводим на /home. В режиме владельца (вход выключен) студия открывается сразу,
 * как и в локальной сборке.
 */
export function SiteEntryGate({ children }: { children: React.ReactNode }) {
  const [ready, setReady] = useState(false);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const st = await fetch("/api/auth/status", { credentials: "same-origin" }).then((r) => r.json());
        const required = Boolean(st?.auth_required || st?.site_auth_required);
        if (required) {
          const probe = await fetch("/api/projects", { credentials: "same-origin" });
          if (probe.status === 401 || probe.status === 403) {
            window.location.replace("/home");
            return;
          }
        }
      } catch {
        // Бэкенд недоступен — не запираем студию из-за сетевой ошибки.
      }
      if (alive) setReady(true);
    })();
    return () => {
      alive = false;
    };
  }, []);

  // Пока проверяем вход, показываем лёгкую заглушку на весь экран, а не пустоту:
  // на телефоне пустой экран выглядит как «сайт не загрузился».
  if (!ready) {
    return (
      <div
        className="flex h-dvh w-full flex-col items-center justify-center gap-4 bg-[#0e0e10] px-6"
        role="status"
        aria-label="VIA Studio"
      >
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src="/via-logo.png" alt="VIA" className="h-8 w-auto opacity-90" />
        <div className="h-1 w-32 overflow-hidden rounded-full bg-white/10">
          <div className="h-full w-1/2 animate-pulse rounded-full bg-[#2dd4bf]" />
        </div>
      </div>
    );
  }
  return <>{children}</>;
}
