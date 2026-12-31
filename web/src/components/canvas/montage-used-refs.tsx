"use client";

import type { MontageBoardUsedRef } from "@/lib/types";
import { toThumbnailUrl } from "@/lib/thumbnail-url";
import { useT } from "@/i18n/provider";

const ACCENT = "rgba(209,254,23,1)";
const KIND_LABELS: Record<string, string> = {
  location: "локация",
  character: "персонаж",
  item: "предмет",
  previous: "прошлый кадр",
  other: "реф",
};

/** Та же полоса, что под кадром, но карточки больше в 2.5 раза. */
export function UsedRefsStrip({
  refs,
  onPreview,
}: {
  refs: MontageBoardUsedRef[];
  onPreview: (p: { url: string; kind: "image"; label: string }) => void;
}) {
  const tr = useT("canvas");

  if (!refs.length) {
    return <div className="mt-[0.625rem] text-[12px] text-white/25">—</div>;
  }

  return (
    <div className="mt-[0.625rem]">
      <div className="flex flex-wrap items-start gap-[0.625rem]">
        {refs.map((ref) => {
          const kind = tr(KIND_LABELS[ref.kind] ?? ref.kind ?? "реф");
          const title = ref.name || ref.code || kind;
          const subtitle =
            ref.code && ref.code.toLowerCase() !== title.toLowerCase()
              ? ref.code
              : undefined;
          const usage = usageText(ref, tr);
          const tip = [
            ref.description ||
              (subtitle
                ? tr("{kind}: {title} ({sub})", {
                    kind,
                    title,
                    sub: subtitle,
                  })
                : tr("{kind}: {title}", { kind, title })),
            usage ? tr("используется: {usage}", { usage }) : "",
          ]
            .filter(Boolean)
            .join("\n");
          return (
            <span
              key={ref.key}
              className="group relative flex min-w-0 max-w-[18.125rem] items-center gap-[0.625rem]"
            >
              <span className="relative h-[5.625rem] w-[5.625rem] shrink-0">
                <button
                  type="button"
                  className="h-full w-full overflow-hidden rounded-[0.9375rem] border border-white/12 bg-black/30 transition hover:border-amber-400/50"
                  title={tip}
                  onClick={() => {
                    if (ref.image_url) {
                      onPreview({
                        url: ref.image_url,
                        kind: "image",
                        label: subtitle ? `${title} · ${subtitle}` : title,
                      });
                    }
                  }}
                >
                  {ref.image_url ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img
                      src={toThumbnailUrl(ref.image_url)}
                      alt={title}
                      className="h-full w-full object-cover transition group-hover:brightness-110"
                    />
                  ) : (
                    <span className="flex h-full w-full items-center justify-center text-[1.25rem] leading-none text-white/30">
                      {tr("нет")}
                      <br />
                      {tr("фото")}
                    </span>
                  )}
                </button>
              </span>
              <span className="min-w-0 leading-tight">
                <span
                  className="block truncate text-[1.25rem] uppercase tracking-wide"
                  style={{ color: ACCENT }}
                >
                  {kind}
                </span>
                <span
                  className="block truncate text-[1.5625rem] text-white/85"
                  title={title}
                >
                  {title}
                </span>
                {subtitle ? (
                  <span
                    className="block truncate font-mono text-[1.40625rem] text-white/45"
                    title={subtitle}
                  >
                    {subtitle}
                  </span>
                ) : null}
              </span>
            </span>
          );
        })}
      </div>
    </div>
  );
}

function usageText(
  ref: MontageBoardUsedRef,
  tr: ReturnType<typeof useT>,
): string {
  return (ref.usages ?? [])
    .map((usage) => {
      const marks: string[] = [];
      if (typeof usage.start_index === "number") {
        marks.push(`${tr("старт")} Image ${usage.start_index}`);
      }
      if (typeof usage.end_index === "number") {
        marks.push(`END Image ${usage.end_index}`);
      }
      return `${usage.shot_id}: ${marks.join(", ")}`;
    })
    .join(" · ");
}
