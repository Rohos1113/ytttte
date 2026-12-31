"use client";

import { useEffect, useState } from "react";
import { CLIENT_STUDIO_VERSION } from "@/lib/studio-version";
import { useT } from "@/i18n/provider";
import { cn } from "@/lib/utils";

type ServerVersion = {
  build: number;
  sha: string;
  label: string;
  backend_git?: string;
  ui_baked_build?: number;
  ui_stale?: boolean;
  attach_expected?: string;
  backend_attach?: string;
  backend_ok?: boolean;
  orchestrator_expected?: string;
  backend_orchestrator?: string;
  orchestrator_ok?: boolean;
  pipeline_ok?: boolean;
  text_llm_provider?: string;
  text_llm_label?: string;
  text_llm_model?: string;
  text_llm_enabled?: boolean;
  vps_relay?: boolean;
  vps_relay_base_url?: string;
};

export function StudioVersionBadge() {
  const t = useT("shell");
  const [server, setServer] = useState<ServerVersion | null>(null);

  useEffect(() => {
    let cancelled = false;
    const load = () => {
      fetch("/api/studio-version", { cache: "no-store" })
        .then((r) => (r.ok ? r.json() : null))
        .then((data: ServerVersion | null) => {
          if (!cancelled && data?.label) setServer(data);
        })
        .catch(() => undefined);
    };
    load();
    // Бейдж — индикатор «UI/бэкенд устарели»: опрашиваем периодически и на
    // возврат фокуса, иначе открытая вкладка держит старый sha после рестарта.
    const onFocus = () => load();
    window.addEventListener("focus", onFocus);
    const timer = window.setInterval(load, 30_000);
    return () => {
      cancelled = true;
      window.removeEventListener("focus", onFocus);
      window.clearInterval(timer);
    };
  }, []);

  const backendGit = (server?.backend_git || "").slice(0, 7);
  // Показываем git бэкенда — это то, что реально крутит генерацию.
  // UI sha в label путает: «не обновляется», хотя Python уже новый.
  const displayLabel = backendGit
    ? `v${server?.build ?? "?"} · ${backendGit}`
    : (server?.label ?? CLIENT_STUDIO_VERSION);
  const uiStale = server != null && server.ui_stale === true;
  const backendStale =
    server != null && (server.pipeline_ok === false || server.backend_ok === false);
  const llmLabel = server?.text_llm_label?.trim() || "";

  // Сборка, ЗАГРУЖЕННАЯ в этой вкладке. Бейдж выше показывает версию сервера,
  // поэтому открытая со старым бандлом вкладка выглядела «новой» — сравниваем
  // и подсвечиваем, что UI отстал.
  const clientBuild = Number((CLIENT_STUDIO_VERSION.match(/(\d+)/) || [])[1] ?? 0);
  const clientStale = server != null && clientBuild > 0 && server.build > clientBuild;
  const reload = () => {
    if (typeof window === "undefined") return;
    window.location.reload();
  };

  // Вкладка со старым бандлом обновляется сама. Иначе после каждой пересборки
  // UI человек остаётся на старом экране (а если попал в момент сборки — на
  // пустой странице) и выглядит это как «кнопки пропали». Один раз на сборку,
  // и не дёргаем, если человек прямо сейчас что-то печатает.
  useEffect(() => {
    if (!clientStale || typeof window === "undefined") return;
    const key = `studio-ui-autoreload:${server?.build ?? 0}`;
    try {
      if (window.sessionStorage.getItem(key)) return;
      window.sessionStorage.setItem(key, "1");
    } catch {
      return;
    }
    const timer = window.setTimeout(() => {
      const active = document.activeElement as HTMLElement | null;
      const editing =
        active != null &&
        (active.tagName === "TEXTAREA" ||
          active.tagName === "INPUT" ||
          active.isContentEditable);
      if (editing) return;
      reload();
    }, 2500);
    return () => window.clearTimeout(timer);
  }, [clientStale, server?.build]);

  return (
    <span className="inline-flex items-center gap-1.5">
      <span
        onClick={clientStale ? reload : undefined}
        className={cn(
          "inline-flex items-center rounded border px-1.5 py-px font-mono text-[10px] leading-none tracking-normal normal-case",
          clientStale || uiStale || backendStale
            ? "border-amber-500/50 bg-amber-500/10 text-amber-300"
            : "border-border/60 bg-muted/40 text-muted-foreground",
          clientStale && "cursor-pointer hover:bg-amber-500/20",
        )}
        title={
          clientStale
            ? t("Вкладка держит старый UI ({client}), на сервере v{build}. Нажми, чтобы обновить.", { client: CLIENT_STUDIO_VERSION, build: server?.build ?? "?" })
            : uiStale
              ? t("Старый UI в кэше ({client}). Сервер: {label}. Ctrl+F5 или FIX-VERSION.cmd", { client: CLIENT_STUDIO_VERSION, label: server?.label ?? "?" })
              : server && server.pipeline_ok === false
                ? t("Python устарел: attach={attach}", { attach: server.backend_attach ?? "?" })
                : `backend git=${backendGit || "?"} · UI ${server?.label ?? CLIENT_STUDIO_VERSION}`
        }
      >
        {displayLabel}
        {uiStale || clientStale ? " !" : null}
      </span>
      {clientStale ? (
        <button
          type="button"
          onClick={reload}
          className="fixed bottom-4 right-4 z-[400] inline-flex items-center gap-2 rounded-lg border border-amber-500/60 bg-amber-500/15 px-3 py-2 text-[12px] font-medium text-amber-200 shadow-lg backdrop-blur hover:bg-amber-500/25"
          title={t("В этой вкладке загружен UI {client}, сервер отдаёт v{build}", { client: CLIENT_STUDIO_VERSION, build: server?.build ?? "?" })}
        >
          {t("Доступна новая версия UI — обновить")}
        </button>
      ) : null}
      {server?.vps_relay ? (
        <span
          className="inline-flex items-center rounded border border-blue-500/50 bg-blue-500/10 px-1.5 py-px font-mono text-[10px] leading-none text-blue-300"
          title={t("GPT трафик проксируется через VPS-relay: {url}", { url: server.vps_relay_base_url ?? "" })}
        >
          🔒 relay
        </span>
      ) : null}
    </span>
  );
}
