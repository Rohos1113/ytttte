"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Loader2, Plus, Trash2, Upload, X } from "lucide-react";
import { toast } from "sonner";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { errorMessageFromUnknown } from "@/lib/error-message";
import type {
  MontageBoardCharacterRef,
  MontageBoardFrame,
  MontageBoardParentRef,
  MontageBoardUsedRef,
  MontageManualRef,
  MontageRefAsset,
  MontageRefKindChoice,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { toThumbnailUrl } from "@/lib/thumbnail-url";
import { useT } from "@/i18n/provider";

const ACCENT = "rgba(209,254,23,1)";

const FALLBACK_KINDS: MontageRefKindChoice[] = [
  { id: "character", label: "персонаж" },
  { id: "item", label: "предмет" },
  { id: "background", label: "фон" },
  { id: "other", label: "реф кадра" },
];

type Thumb = {
  key: string;
  kind: string;
  title: string;
  /** Код рефа (c02) или пусто. */
  subtitle?: string;
  imageUrl: string | null | undefined;
  source: "parent" | "character" | "item" | "manual";
  id: string;
  canDelete: boolean;
  /** Подсказка из промта (описание рефа), если есть. */
  tip?: string;
};

function isShotChild(
  fr: MontageBoardFrame,
  pendingKind?: "parent" | "child" | "" | null,
): boolean {
  if (pendingKind === "parent") return false;
  if (pendingKind === "child") return true;
  if (fr.shot_kind === "parent") return false;
  if (fr.shot_kind === "child") return true;
  return (
    typeof fr.shot_parent_number === "number" &&
    fr.shot_parent_number > 0 &&
    fr.shot_parent_number !== fr.number
  );
}

function parentThumbFrom(
  tr: ReturnType<typeof useT>,
  parent: MontageBoardParentRef | null,
  parentFrame?: MontageBoardFrame | null,
  child?: MontageBoardFrame,
): MontageBoardParentRef | null {
  if (parent && (!child || parent.number !== child.number)) return parent;
  if (
    parentFrame &&
    child &&
    parentFrame.number !== child.number
  ) {
    return {
      number: parentFrame.number,
      label: tr("родитель #{n}", { n: parentFrame.number }),
      image_url: parentFrame.image_parent_url || parentFrame.image_shot1_url,
    };
  }
  return null;
}

function thumbsForFrame(
  tr: ReturnType<typeof useT>,
  fr: MontageBoardFrame,
  parentFrame?: MontageBoardFrame | null,
  pendingKind?: "parent" | "child" | "" | null,
): Thumb[] {
  const chars: MontageBoardCharacterRef[] = fr.group_character_refs ?? [];
  const items: MontageBoardCharacterRef[] = fr.item_refs ?? [];
  const manual: MontageManualRef[] = fr.manual_refs ?? [];
  const ownUrl = (fr.image_shot1_url || "").trim();
  const out: Thumb[] = [];
  const child = isShotChild(fr, pendingKind);
  const parent = child ? parentThumbFrom(tr, fr.ref_parent ?? null, parentFrame, fr) : null;
  // У дочернего шота still родителя — всегда, даже если URL совпал с картинкой кадра.
  if (parent) {
    out.push({
      key: `parent-${parent.number}`,
      kind: "родитель",
      title: parent.label || tr("родитель #{n}", { n: parent.number }),
      imageUrl: parent.image_url,
      source: "parent",
      id: String(parent.number),
      canDelete: true,
    });
  }
  const pushIfNotSelf = (t: Thumb) => {
    const url = (t.imageUrl || "").trim();
    if (ownUrl && url && url === ownUrl) return;
    out.push(t);
  };
  // Персонажи/предметы сцены — на VO-родителе. После child→parent still родителя нет.
  if (!child) {
    for (const c of chars) {
      const code = (c.code || c.id || "").trim();
      const who = (c.name || "").trim() || code;
      pushIfNotSelf({
        key: `char-${c.id}`,
        kind: "персонаж",
        title: who,
        subtitle: code && code.toLowerCase() !== who.toLowerCase() ? code : undefined,
        imageUrl: c.image_url,
        source: "character",
        id: c.id,
        canDelete: true,
      });
    }
    for (const it of items) {
      const code = (it.code || it.id || "").trim();
      const who = (it.name || "").trim() || code;
      pushIfNotSelf({
        key: `item-${it.id}`,
        kind: "предмет",
        title: who,
        subtitle: code && code.toLowerCase() !== who.toLowerCase() ? code : undefined,
        imageUrl: it.image_url,
        source: "item",
        id: it.id,
        canDelete: true,
      });
    }
  }
  for (const m of manual) {
    pushIfNotSelf({
      key: `manual-${m.id}`,
      kind: m.kind_label || "реф",
      title: m.name || m.kind_label || tr("реф"),
      imageUrl: m.image_url,
      source: "manual",
      id: m.id,
      canDelete: true,
    });
  }
  return out;
}

const USED_REF_KIND_LABELS: Record<string, string> = {
  location: "локация",
  character: "персонаж",
  item: "предмет",
  previous: "прошлый кадр",
  other: "реф",
};

/**
 * Фактические рефы из промтов Image 1…N (локация, персонажи, предметы,
 * прошлые кадры) в том же виде, что и приложенные к кадру.
 */
function usedRefThumbs(refs: MontageBoardUsedRef[]): Thumb[] {
  return refs.map((ref) => {
    const kind = USED_REF_KIND_LABELS[ref.kind] ?? ref.kind ?? "реф";
    const title = ref.name || ref.code || kind;
    const code = (ref.code || "").trim();
    const subtitle =
      code && code.toLowerCase() !== title.toLowerCase() ? code : undefined;
    return {
      key: ref.key,
      kind,
      title,
      subtitle,
      imageUrl: ref.image_url,
      source: "manual",
      id: ref.key,
      canDelete: false,
      tip: ref.description || undefined,
    };
  });
}

const GROUP_FILTERS: { id: string; label: string }[] = [
  { id: "all", label: "все" },
  { id: "character", label: "персонажи" },
  { id: "item", label: "предметы" },
  { id: "background", label: "фоны" },
];

/**
 * Рефы кадра — маленькой полосой прямо под его картинкой, без отдельной строки
 * доски: имя каждого рефа видно в подсказке, а `+` открывает окно, где можно
 * приложить уже готового персонажа / предмет проекта или загрузить новый файл
 * под своим именем. Имя дальше показывается на доске и уходит в промт кадра.
 */
export function FrameRefsStrip({
  projectId,
  frame,
  parentFrame,
  pendingKind,
  kinds,
  disabled,
  onPreview,
  onChanged,
  onPromoteToParent,
  usedRefs,
}: {
  projectId: number | null;
  frame: MontageBoardFrame;
  parentFrame?: MontageBoardFrame | null;
  /** Очередь / только что нажатая роль: parent — сразу убрать still родителя. */
  pendingKind?: "parent" | "child" | "" | null;
  kinds: MontageRefKindChoice[] | undefined;
  disabled?: boolean;
  onPreview: (p: { url: string; kind: "image"; label: string }) => void;
  onChanged: () => void;
  /** Снять still родителя = сделать кадр родительским. */
  onPromoteToParent?: () => Promise<void> | void;
  /** Фактические рефы из промтов; вместо них полоса не показывает приложенные. */
  usedRefs?: MontageBoardUsedRef[];
}) {
  const [open, setOpen] = useState(false);
  const [group, setGroup] = useState("all");
  const fileRef = useRef<HTMLInputElement>(null);
  const [kind, setKind] = useState("character");
  const [name, setName] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const tr = useT("canvas");

  const assets = useQuery({
    queryKey: ["montage-ref-assets", projectId],
    queryFn: () => api.montageRefAssets(projectId as number),
    enabled: open && projectId != null,
    staleTime: 30_000,
  });

  const frameItems = thumbsForFrame(tr, frame, parentFrame, pendingKind);
  const showUsed = usedRefs !== undefined;
  const items = usedRefs ? usedRefThumbs(usedRefs) : frameItems;
  const attached = new Set(
    frameItems
      .filter((t) => t.source !== "parent")
      .map((t) => t.title.trim().toLowerCase())
      .filter(Boolean),
  );
  const kindList = kinds && kinds.length ? kinds : FALLBACK_KINDS;
  const library = assets.data?.assets ?? [];
  const groupsPresent = new Set(library.map((a) => a.kind));
  const visibleAssets =
    group === "all" ? library : library.filter((a) => a.kind === group);
  const grouped: { kind: string; label: string; rows: MontageRefAsset[] }[] = [];
  for (const f of GROUP_FILTERS) {
    if (f.id === "all") continue;
    const rows = visibleAssets.filter((a) => a.kind === f.id);
    if (rows.length) grouped.push({ kind: f.id, label: f.label, rows });
  }

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      // Доска монтажа слушает тот же Escape: перехватываем на capture, иначе
      // закрытие окна рефов заодно закрывает всю панель.
      e.stopImmediatePropagation();
      e.preventDefault();
      setOpen(false);
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open]);

  useEffect(() => {
    if (disabled) setOpen(false);
  }, [disabled]);

  const guard = useCallback(
    async (run: () => Promise<unknown>) => {
      setBusy(true);
      try {
        await run();
        onChanged();
      } catch (e) {
        toast.error(errorMessageFromUnknown(e));
      } finally {
        setBusy(false);
      }
    },
    [onChanged],
  );

  const link = (asset: { file: string; kind: string; name: string }) =>
    void guard(async () => {
      if (projectId == null) return;
      await api.linkMontageFrameRef(projectId, frame.number, {
        file: asset.file,
        kind: asset.kind,
        name: asset.name,
      });
      toast.success(tr("{name} → кадр #{n}", { name: asset.name, n: frame.number }));
    });

  const upload = () =>
    void guard(async () => {
      if (projectId == null || !file) return;
      const text = name.trim();
      if (!text) {
        toast.error(tr("Дай рефу имя — под ним он будет виден в монтаже"));
        return;
      }
      await api.addMontageFrameRef(projectId, frame.number, {
        kind,
        name: text,
        file,
      });
      setName("");
      setFile(null);
      if (fileRef.current) fileRef.current.value = "";
      toast.success(tr("{name} → кадр #{n}", { name: text, n: frame.number }));
    });

  const remove = (refId: string, source: Thumb["source"]) =>
    void guard(async () => {
      if (source === "parent") {
        if (!onPromoteToParent) {
          toast.error(tr("этот реф — still родителя, смените роль на «Родитель»"));
          return;
        }
        await onPromoteToParent();
        return;
      }
      if (projectId == null) return;
      const res = await api.deleteMontageFrameRef(
        projectId,
        frame.number,
        refId,
        source,
      );
      if (!res.ok) {
        toast.error(tr("не удалось убрать реф"));
        return;
      }
      toast.success(tr("реф убран с кадра"));
    });

  return (
    <div className="mt-1">
      <div className="flex flex-wrap items-start gap-1">
        {items.map((t) => (
          <span
            key={t.key}
            className={cn(
              "group relative flex min-w-0",
              showUsed
                ? "w-[9rem] max-w-[9rem] flex-col items-stretch gap-1"
                : "max-w-[7.25rem] items-center gap-1",
            )}
          >
            <span
              className={cn(
                "relative shrink-0",
                showUsed ? "h-[9rem] w-[9rem]" : "h-9 w-9",
              )}
            >
              <button
                type="button"
                className="relative h-full w-full overflow-hidden rounded-md border border-white/12 bg-black/30 transition hover:border-amber-400/50"
                title={
                  t.tip ||
                  (t.subtitle
                    ? tr("{kind}: {title} ({sub})", {
                        kind: tr(t.kind),
                        title: t.title,
                        sub: t.subtitle,
                      })
                    : tr("{kind}: {title}", {
                        kind: tr(t.kind),
                        title: t.title,
                      }))
                }
                onClick={() => {
                  if (t.imageUrl) {
                    onPreview({
                      url: t.imageUrl,
                      kind: "image",
                      label: t.subtitle ? `${t.title} · ${t.subtitle}` : t.title,
                    });
                  }
                }}
              >
                {t.imageUrl ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img
                    src={toThumbnailUrl(t.imageUrl)}
                    alt={t.title}
                    loading="lazy"
                    decoding="async"
                    className="h-full w-full object-cover transition group-hover:brightness-110"
                  />
                ) : (
                  <span className="flex h-full w-full items-center justify-center text-[8px] leading-none text-white/30">
                    {tr("нет")}
                    <br />
                    {tr("фото")}
                  </span>
                )}
                {showUsed ? (
                  <span
                    className="pointer-events-none absolute left-1 top-1 rounded bg-black/75 px-1 py-0.5 text-[8px] uppercase leading-none tracking-wide"
                    style={{ color: ACCENT }}
                  >
                    {tr(t.kind)}
                  </span>
                ) : null}
              </button>
              {t.canDelete ? (
                <button
                  type="button"
                  title={tr("Убрать «{name}»", { name: t.title })}
                  disabled={disabled || busy}
                  onClick={(e) => {
                    e.stopPropagation();
                    remove(t.id, t.source);
                  }}
                  className="absolute -right-1 -top-1 hidden rounded-full bg-black/80 p-0.5 text-white/70 shadow group-hover:block hover:bg-rose-500/80 hover:text-white disabled:opacity-40"
                >
                  <X className="h-3 w-3" />
                </button>
              ) : null}
            </span>
            <span className="min-w-0 leading-tight">
              {!showUsed ? (
                <span
                  className="block truncate text-[8px] uppercase tracking-wide"
                  style={{ color: ACCENT }}
                >
                  {tr(t.kind)}
                </span>
              ) : null}
              {showUsed && t.subtitle ? (
                <span
                  className="block truncate font-mono text-[9px] text-white/45"
                  title={t.subtitle}
                >
                  {t.subtitle}
                </span>
              ) : null}
              <span
                className={cn(
                  "block text-[10px] text-white/85",
                  showUsed ? "break-words" : "truncate",
                )}
                title={t.title}
              >
                {t.title}
              </span>
              {!showUsed && t.subtitle ? (
                <span
                  className="block truncate font-mono text-[9px] text-white/45"
                  title={t.subtitle}
                >
                  {t.subtitle}
                </span>
              ) : null}
            </span>
          </span>
        ))}
        <button
          type="button"
          aria-label={tr("Референсы кадра #{n}", { n: frame.number })}
          title={tr("Референсы кадра: приложить готовый или загрузить новый")}
          onClick={() => setOpen(true)}
          className="flex h-9 w-7 shrink-0 items-center justify-center rounded-md border border-dashed border-white/12 text-white/30 transition hover:border-white/30 hover:text-white/70"
        >
          <Plus className="h-3.5 w-3.5" />
        </button>
      </div>
      {open && typeof document !== "undefined"
        ? createPortal(
            <div
              className="pointer-events-auto fixed inset-0 z-[10060] flex items-center justify-center bg-black/70 p-6"
              onClick={() => setOpen(false)}
            >
              <div
                onClick={(e) => e.stopPropagation()}
                className="flex max-h-[80vh] w-[44rem] flex-col overflow-hidden rounded-2xl border border-white/12 bg-[#0b0b0b] shadow-2xl"
              >
                <header className="flex items-baseline gap-2 border-b border-white/10 px-4 py-3">
                  <span className="text-sm font-semibold text-white/85">
                    {tr("Референсы кадра #{n}", { n: frame.number })}
                  </span>
                  <span className="text-[11px] text-white/35">
                    {tr("генератор берёт максимум два — приложенные идут первыми")}
                  </span>
                  <button
                    type="button"
                    onClick={() => setOpen(false)}
                    title={tr("Закрыть")}
                    className="ml-auto rounded-md p-1 text-white/40 transition hover:bg-white/10 hover:text-white"
                  >
                    <X className="h-4 w-4" />
                  </button>
                </header>

                <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
                  <p className="text-[10px] uppercase tracking-wide text-white/35">
                    {tr("приложено к кадру")}
                  </p>
                  {frameItems.length ? (
                    <ul className="mt-1.5 flex flex-wrap gap-2">
                      {frameItems.map((t) => (
                        <li
                          key={t.key}
                          className="flex w-[13rem] items-center gap-2 rounded-lg border border-white/10 bg-black/30 p-1.5"
                        >
                          <span className="h-10 w-10 shrink-0 overflow-hidden rounded-md border border-white/10 bg-black/40">
                            {t.imageUrl ? (
                              // eslint-disable-next-line @next/next/no-img-element
                              <img
                                src={t.imageUrl}
                                alt={t.title}
                                className="h-full w-full object-cover"
                              />
                            ) : null}
                          </span>
                          <span className="min-w-0 flex-1">
                            <span
                              className="block text-[9px] uppercase tracking-wide"
                              style={{ color: ACCENT }}
                            >
                              {tr(t.kind)}
                            </span>
                            <span className="block truncate text-[11px] text-white/80">
                              {t.title}
                            </span>
                            {t.subtitle ? (
                              <span className="block truncate font-mono text-[10px] text-white/45">
                                {t.subtitle}
                              </span>
                            ) : null}
                          </span>
                          {t.canDelete ? (
                            <button
                              type="button"
                              title={tr("Убрать реф «{name}»", { name: t.title })}
                              disabled={disabled || busy}
                              onClick={() => remove(t.id, t.source)}
                              className="rounded-md p-1 text-white/30 transition hover:bg-white/10 hover:text-rose-200 disabled:opacity-40"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          ) : (
                            <span className="text-[9px] text-white/25">{tr("сцена")}</span>
                          )}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="mt-1 text-[11px] text-white/35">
                      {tr("пока ничего не приложено")}
                    </p>
                  )}

                  <p className="mt-4 text-[10px] uppercase tracking-wide text-white/35">
                    {tr("уже есть в проекте — по группам")}
                  </p>
                  <div className="mt-1.5 flex flex-wrap gap-1">
                    {GROUP_FILTERS.map((f) => {
                      const empty = f.id !== "all" && !groupsPresent.has(f.id);
                      return (
                        <button
                          key={f.id}
                          type="button"
                          disabled={empty}
                          onClick={() => setGroup(f.id)}
                          className={cn(
                            "rounded-md border px-2 py-0.5 text-[11px] leading-none transition disabled:opacity-30",
                            group === f.id
                              ? "border-transparent font-semibold text-black"
                              : "border-white/12 text-white/65 hover:border-white/30 hover:text-white",
                          )}
                          style={group === f.id ? { backgroundColor: ACCENT } : undefined}
                        >
                          {tr(f.label)}
                        </button>
                      );
                    })}
                  </div>
                  {assets.isLoading ? (
                    <p className="mt-1 text-[11px] text-white/35">{tr("читаю папки проекта…")}</p>
                  ) : library.length === 0 ? (
                    <p className="mt-1 text-[11px] text-white/35">
                      {tr("в проекте пока нет готовых персонажей, предметов и фонов — загрузи файл ниже")}
                    </p>
                  ) : grouped.length === 0 ? (
                    <p className="mt-1 text-[11px] text-white/35">
                      {tr("в этой группе пока пусто")}
                    </p>
                  ) : (
                    grouped.map((g) => (
                      <div key={g.kind} className="mt-2">
                        <p className="text-[10px] uppercase tracking-wide text-white/40">
                          {tr(g.label)}
                        </p>
                        <ul className="mt-1 flex flex-wrap gap-2">
                          {g.rows.map((a) => {
                            const already = attached.has(a.name.trim().toLowerCase());
                            return (
                              <li key={a.file}>
                                <button
                                  type="button"
                                  disabled={disabled || busy || already}
                                  onClick={() => link(a)}
                                  title={
                                    already
                                      ? tr("{name} уже приложен", { name: a.name })
                                      : tr("Приложить {kind}: {name}", { kind: a.kind_label, name: a.name })
                                  }
                                  className={cn(
                                    "flex w-[7.5rem] flex-col items-stretch gap-1 rounded-lg border p-1.5 text-left transition",
                                    already
                                      ? "border-white/10 bg-white/[0.02] opacity-45"
                                      : "border-white/10 bg-black/30 hover:border-white/30 hover:bg-white/[0.06]",
                                  )}
                                >
                                  <span className="h-16 w-full overflow-hidden rounded-md border border-white/10 bg-black/40">
                                    {a.image_url ? (
                                      // eslint-disable-next-line @next/next/no-img-element
                                      <img
                                        src={a.image_url}
                                        alt={a.name}
                                        className="h-full w-full object-cover"
                                      />
                                    ) : null}
                                  </span>
                                  <span className="text-[9px] uppercase tracking-wide text-white/35">
                                    {a.kind_label} · {a.code}
                                  </span>
                                  <span className="truncate text-[11px] text-white/80">
                                    {a.name}
                                  </span>
                                </button>
                              </li>
                            );
                          })}
                        </ul>
                      </div>
                    ))
                  )}

                  <p className="mt-4 text-[10px] uppercase tracking-wide text-white/35">
                    {tr("загрузить новый — файл и имя")}
                  </p>
                  <div className="mt-1.5 rounded-lg border border-white/10 bg-black/25 p-2">
                    <div className="flex flex-wrap items-center gap-1">
                      {kindList.map((k) => (
                        <button
                          key={k.id}
                          type="button"
                          disabled={disabled || busy}
                          onClick={() => setKind(k.id)}
                          className={cn(
                            "rounded-md border px-2 py-0.5 text-[11px] leading-none transition disabled:opacity-40",
                            kind === k.id
                              ? "border-transparent font-semibold text-black"
                              : "border-white/12 text-white/65 hover:border-white/30 hover:text-white",
                          )}
                          style={kind === k.id ? { backgroundColor: ACCENT } : undefined}
                        >
                          {tr(k.label)}
                        </button>
                      ))}
                    </div>
                    <div className="mt-2 flex items-center gap-2">
                      <input
                        ref={fileRef}
                        type="file"
                        accept="image/png,image/jpeg,image/webp"
                        className="hidden"
                        onChange={(e) => setFile(e.target.files?.[0] ?? null)}
                      />
                      <button
                        type="button"
                        disabled={disabled || busy}
                        onClick={() => fileRef.current?.click()}
                        className="inline-flex shrink-0 items-center gap-1 rounded-md border border-white/15 px-2 py-1 text-[11px] text-white/70 transition hover:border-white/35 hover:text-white disabled:opacity-40"
                      >
                        <Upload className="h-3 w-3" />
                        {file ? tr("другой файл") : tr("выбрать файл")}
                      </button>
                      <input
                        className="min-w-0 flex-1 rounded-md border border-white/12 bg-black/40 px-2 py-1 text-[11px] outline-none focus:border-white/30 disabled:opacity-40"
                        placeholder={file ? tr("имя для {name}", { name: file.name }) : tr("имя рефа в монтаже")}
                        value={name}
                        disabled={disabled || busy}
                        onChange={(e) => setName(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && file && name.trim()) {
                            e.preventDefault();
                            upload();
                          }
                        }}
                      />
                      <button
                        type="button"
                        disabled={disabled || busy || !file || !name.trim()}
                        onClick={upload}
                        className="inline-flex shrink-0 items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-semibold text-black transition disabled:opacity-40"
                        style={{ backgroundColor: ACCENT }}
                      >
                        {busy ? <Loader2 className="h-3 w-3 animate-spin" /> : null}
                        {tr("приложить")}
                      </button>
                    </div>
                  </div>
                </div>
              </div>
            </div>,
            document.body,
          )
        : null}
    </div>
  );
}
