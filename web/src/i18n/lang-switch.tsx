"use client";

/**
 * Компактный переключатель языка RU | EN для публичных и студийных поверхностей.
 *
 * Язык живёт в общем prefs-сторе (`vp-user-prefs`): `useSetLang()` пишет
 * `lang`, сразу обновляет `<html lang>` / `data-lang` и перерисовывает всё
 * дерево без перезагрузки. Начальное состояние — из `useLang()`, поэтому
 * выбранный пункт и `aria-pressed` всегда совпадают с языком интерфейса.
 */

import { cn } from "@/lib/utils";
import { useLang, useSetLang, useT } from "./provider";
import type { Locale } from "./core.ts";

const LANGS: { code: Locale; short: string; name: string }[] = [
  { code: "ru", short: "RU", name: "Русский" },
  { code: "en", short: "EN", name: "English" },
];

export function LangSwitch({
  size = "md",
  className,
}: {
  size?: "sm" | "md";
  className?: string;
}) {
  const t = useT("misc");
  const lang = useLang();
  const setLang = useSetLang();
  const label = t("Язык интерфейса");

  return (
    <div
      role="group"
      aria-label={label}
      title={label}
      data-lang-switch=""
      className={cn(
        "inline-flex shrink-0 items-center gap-0.5 border border-white/10 bg-white/[0.05]",
        size === "sm" ? "rounded-[8px] p-0.5" : "rounded-[10px] p-0.5",
        className,
      )}
    >
      {LANGS.map(({ code, short, name }) => {
        const active = lang === code;
        const full = code === "ru" ? t("Русский") : name;
        return (
          <button
            key={code}
            type="button"
            aria-pressed={active}
            aria-label={full}
            title={full}
            data-lang-option={code}
            onClick={() => {
              if (!active) setLang(code);
            }}
            className={cn(
              "inline-flex items-center justify-center font-medium leading-none transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#5fd6bf]/70",
              size === "sm"
                ? "h-7 min-w-[24px] rounded-[6px] px-1 text-[10px]"
                : "h-8 min-w-[34px] rounded-[7px] px-2.5 text-[12px]",
              active
                ? "bg-[#2dd4bf]/20 text-[#b9f5ec] ring-1 ring-[#2dd4bf]/40"
                : "text-zinc-400 hover:bg-white/[0.06] hover:text-white",
            )}
          >
            {short}
          </button>
        );
      })}
    </div>
  );
}
