"use client";

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Check, Images, Loader2, Upload, X } from "lucide-react";
import { toast } from "sonner";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { errorMessageFromUnknown } from "@/lib/error-message";
import type {
  MontageBoardFrame,
  MontageBoardUsedRef,
  MontageManualRef,
  MontageRefAsset,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { attachedRefCount, refFileKey, refIsHidden } from "@/lib/montage-image-refs";
import { useT } from "@/i18n/provider";

const ACCENT = "rgba(209,254,23,1)";

const USED_KIND_LABELS: Record<string, string> = {
  location: "локация",
  character: "персонаж",
  item: "предмет",
  previous: "прошлый кадр",
  other: "реф",
};

const GROUP_FILTERS: { id: string; label: string }[] = [
  { id: "all", label: "все" },
  { id: "character", label: "персонажи" },
  { id: "item", label: "предметы" },
  { id: "background", label: "фоны" },
];

const UPLOAD_KINDS = [
  { id: "character", label: "персонаж" },
  { id: "item", label: "предмет" },
  { id: "background", label: "фон" },
  { id: "other", label: "реф кадра" },
];

const norm = (s: string | null | undefined) => (s || "").trim().toLowerCase();

function CheckMark({ checked }: { checked: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        "flex h-4 w-4 shrink-0 items-center justify-center rounded border transition",
        checked
          ? "border-transparent text-black"
          : "border-white/25 bg-black/40 text-transparent",
      )}
      style={checked ? { backgroundColor: ACCENT } : undefined}
    >
      <Check className="h-3 w-3" strokeWidth={3} />
    </span>
  );
}

/**
 * Кнопка в углу изображения шота: открывает окно референсов кадра.
 * В окне видно, что реально стоит в промте, что приложено вручную и что есть
 * в проекте; всё выбирается чекбоксами. Снятие рефа обратимо (ref_hidden),
 * файлы не удаляются.
 */
export function FrameRefsCorner({
  projectId,
  frame,
  usedRefs,
  imageLabel,
  disabled,
  onChanged,
}: {
  projectId: number | null;
  frame: MontageBoardFrame;
  usedRefs?: MontageBoardUsedRef[];
  imageLabel?: string;
  disabled?: boolean;
  onChanged?: () => void;
}) {
  const tr = useT("canvas");
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [hidden, setHidden] = useState<Set<string>>(
    () => new Set((frame.hidden_refs ?? []).map(norm)),
  );
  const [group, setGroup] = useState("all");
  const [kind, setKind] = useState("character");
  const [name, setName] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const assets = useQuery({
    queryKey: ["montage-ref-assets", projectId],
    queryFn: () => api.montageRefAssets(projectId as number),
    enabled: open && projectId != null,
    staleTime: 30_000,
  });

  useEffect(() => {
    if (open) {
      setHidden(new Set((frame.hidden_refs ?? []).map(norm)));
    }
  }, [frame.hidden_refs, open]);

  useEffect(() => {
    setHidden(new Set((frame.hidden_refs ?? []).map(norm)));
  }, [frame.hidden_refs]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      // Доска монтажа слушает тот же Escape: перехватываем на capture.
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

  const used = usedRefs ?? [];
  const manualRefs = frame.manual_refs ?? [];
  const manualFiles = new Set(manualRefs.map((m) => refFileKey(m.image_url)).filter(Boolean));
  // Ручные рефы показываем отдельным блоком, чтобы не дублировать их в «промте».
  const usedVisible = used.filter((u) => !manualFiles.has(refFileKey(u.image_url)));

  const autoCodes = new Set<string>();
  for (const ref of used) {
    if (ref.code && ref.kind !== "previous") autoCodes.add(norm(ref.code));
  }

  const count = attachedRefCount(used, manualRefs, hidden);
  const label = imageLabel ? `${tr("Референсы")} ${imageLabel}` : tr("Референсы кадра #{n}", { n: frame.number });

  const library = assets.data?.assets ?? [];
  const visibleAssets =
    group === "all" ? library : library.filter((a) => a.kind === group);
  const grouped: { kind: string; label: string; rows: MontageRefAsset[] }[] = [];
  for (const f of GROUP_FILTERS) {
    if (f.id === "all") continue;
    const rows = visibleAssets.filter((a) => a.kind === f.id);
    if (rows.length) grouped.push({ kind: f.id, label: f.label, rows });
  }

  const guard = async (run: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await run();
      onChanged?.();
    } catch (e) {
      toast.error(errorMessageFromUnknown(e));
    } finally {
      setBusy(false);
    }
  };

  const toggleUsed = (u: MontageBoardUsedRef) => {
    const code = (u.code || "").trim();
    if (!code || u.kind === "other" || projectId == null) return;
    void guard(async () => {
      const selected = hidden.has(norm(code));
      const res = await api.selectMontageFrameRef(
        projectId,
        frame.number,
        code,
        selected,
      );
      setHidden(new Set((res.hidden_refs ?? []).map(norm)));
      toast.success(selected ? tr("реф включён") : tr("реф снят"));
    });
  };

  const removeManual = (m: MontageManualRef) => {
    if (projectId == null) return;
    void guard(async () => {
      await api.deleteMontageFrameRef(projectId, frame.number, m.id, "manual");
      toast.success(tr("реф снят"));
    });
  };

  const toggleAsset = (a: MontageRefAsset) => {
    if (projectId == null) return;
    const manual = manualRefs.find((m) => refFileKey(m.image_url) === refFileKey(a.image_url));
    const code = norm(a.code);
    const auto = autoCodes.has(code);
    const hiddenNow = hidden.has(code);
    const checked = Boolean(manual) || (auto && !hiddenNow);
    void guard(async () => {
      if (checked) {
        if (manual) {
          await api.deleteMontageFrameRef(projectId, frame.number, manual.id, "manual");
        }
        if (auto && !hiddenNow) {
          const res = await api.selectMontageFrameRef(
            projectId,
            frame.number,
            a.code,
            false,
          );
          setHidden(new Set((res.hidden_refs ?? []).map(norm)));
        }
        toast.success(tr("{name} снят", { name: a.name }));
        return;
      }
      if (hiddenNow) {
        const res = await api.selectMontageFrameRef(
          projectId,
          frame.number,
          a.code,
          true,
        );
        setHidden(new Set((res.hidden_refs ?? []).map(norm)));
        toast.success(tr("{name} включён", { name: a.name }));
        return;
      }
      await api.linkMontageFrameRef(projectId, frame.number, {
        file: a.file,
        kind: a.kind,
        name: a.name,
      });
      toast.success(tr("{name} → кадр #{n}", { name: a.name, n: frame.number }));
    });
  };

  const upload = () => {
    if (projectId == null || !file) return;
    const text = name.trim();
    if (!text) {
      toast.error(tr("Дай рефу имя — под ним он будет виден в монтаже"));
      return;
    }
    void guard(async () => {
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
  };

  const modal =
    open && typeof document !== "undefined"
      ? createPortal(
          <div
            className="pointer-events-auto fixed inset-0 z-[10070] flex items-center justify-center bg-black/70 p-6"
            onClick={() => setOpen(false)}
          >
            <div
              role="dialog"
              aria-label={label}
              onClick={(e) => e.stopPropagation()}
              className="flex max-h-[86vh] w-[46rem] max-w-[calc(100vw-2rem)] flex-col overflow-hidden rounded-2xl border border-white/12 bg-[#0b0b0b] shadow-2xl"
            >
              <header className="flex items-baseline gap-2 border-b border-white/10 px-4 py-3">
                <span className="text-sm font-semibold text-white/85">
                  {label}
                </span>
                <span className="text-[11px] text-white/35">
                  {tr("отметь, что идёт в кадр — выбор сохраняется сразу")}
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
                  {tr("в промте")} · {usedVisible.filter((u) => !refIsHidden(u, hidden) && u.image_url).length}
                </p>
                {usedVisible.length ? (
                  <ul className="mt-1.5 grid grid-cols-1 gap-1.5 sm:grid-cols-2">
                    {usedVisible.map((u) => {
                      const code = (u.code || "").trim();
                      const toggleable = Boolean(code) && u.kind !== "other";
                      const checked = !refIsHidden(u, hidden);
                      const kindLabel =
                        USED_KIND_LABELS[u.kind] ?? u.kind ?? tr("реф");
                      return (
                        <li key={u.key}>
                          <button
                            type="button"
                            role="checkbox"
                            aria-checked={checked}
                            disabled={!toggleable || disabled || busy}
                            title={
                              toggleable
                                ? checked
                                  ? tr("Снять реф «{name}» с кадра", { name: u.name })
                                  : tr("Вернуть реф «{name}» в кадр", { name: u.name })
                                : tr("этот реф нельзя снять отдельно")
                            }
                            onClick={() => toggleUsed(u)}
                            className={cn(
                              "flex w-full items-center gap-2 rounded-lg border p-1.5 text-left transition",
                              checked
                                ? "border-white/12 bg-black/30"
                                : "border-white/8 bg-black/10 opacity-60",
                              toggleable &&
                                "hover:border-white/30 hover:bg-white/[0.04]",
                            )}
                          >
                            <CheckMark checked={checked} />
                            <span className="h-9 w-9 shrink-0 overflow-hidden rounded-md border border-white/10 bg-black/40">
                              {u.image_url ? (
                                // eslint-disable-next-line @next/next/no-img-element
                                <img
                                  src={u.image_url}
                                  alt={u.name || code}
                                  className="h-full w-full object-cover"
                                />
                              ) : null}
                            </span>
                            <span className="min-w-0 flex-1">
                              <span className="block text-[9px] uppercase tracking-wide text-white/40">
                                {tr(kindLabel)}
                                {code ? ` · ${code}` : ""}
                              </span>
                              <span className="block truncate text-[11px] text-white/80">
                                {u.name || code || kindLabel}
                              </span>
                            </span>
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <p className="mt-1 text-[11px] text-white/35">
                    {tr("в промте пока нет референсов — выбери ниже")}
                  </p>
                )}

                {manualRefs.length ? (
                  <>
                    <p className="mt-4 text-[10px] uppercase tracking-wide text-white/35">
                      {tr("добавлено вручную")} · {manualRefs.length}
                    </p>
                    <ul className="mt-1.5 grid grid-cols-1 gap-1.5 sm:grid-cols-2">
                      {manualRefs.map((m) => (
                        <li key={m.id}>
                          <button
                            type="button"
                            role="checkbox"
                            aria-checked
                            disabled={disabled || busy}
                            title={tr("Снять реф «{name}»", { name: m.name })}
                            onClick={() => removeManual(m)}
                            className="flex w-full items-center gap-2 rounded-lg border border-white/12 bg-black/30 p-1.5 text-left transition hover:border-white/30 hover:bg-white/[0.04]"
                          >
                            <CheckMark checked />
                            <span className="h-9 w-9 shrink-0 overflow-hidden rounded-md border border-white/10 bg-black/40">
                              {m.image_url ? (
                                // eslint-disable-next-line @next/next/no-img-element
                                <img
                                  src={m.image_url}
                                  alt={m.name}
                                  className="h-full w-full object-cover"
                                />
                              ) : null}
                            </span>
                            <span className="min-w-0 flex-1">
                              <span className="block text-[9px] uppercase tracking-wide text-white/40">
                                {tr(m.kind_label || "реф")}
                                {m.linked ? ` · ${tr("из проекта")}` : ""}
                              </span>
                              <span className="block truncate text-[11px] text-white/80">
                                {m.name}
                              </span>
                            </span>
                          </button>
                        </li>
                      ))}
                    </ul>
                  </>
                ) : null}

                <p className="mt-4 text-[10px] uppercase tracking-wide text-white/35">
                  {tr("есть в проекте — выбери или сними")}
                </p>
                <div className="mt-1.5 flex flex-wrap gap-1">
                  {GROUP_FILTERS.map((f) => {
                    const empty =
                      f.id !== "all" && !library.some((a) => a.kind === f.id);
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
                        style={
                          group === f.id ? { backgroundColor: ACCENT } : undefined
                        }
                      >
                        {tr(f.label)}
                      </button>
                    );
                  })}
                </div>
                {assets.isLoading ? (
                  <p className="mt-1 text-[11px] text-white/35">
                    {tr("читаю папки проекта…")}
                  </p>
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
                          const manual = manualRefs.find(
                            (m) => refFileKey(m.image_url) === refFileKey(a.image_url),
                          );
                          const auto = autoCodes.has(norm(a.code));
                          const checked =
                            Boolean(manual) || (auto && !hidden.has(norm(a.code)));
                          return (
                            <li key={a.file}>
                              <button
                                type="button"
                                role="checkbox"
                                aria-checked={checked}
                                disabled={disabled || busy}
                                title={
                                  checked
                                    ? tr("Снять {kind}: {name}", {
                                        kind: a.kind_label,
                                        name: a.name,
                                      })
                                    : tr("Выбрать {kind}: {name}", {
                                        kind: a.kind_label,
                                        name: a.name,
                                      })
                                }
                                onClick={() => toggleAsset(a)}
                                className={cn(
                                  "flex w-[8.5rem] flex-col items-stretch gap-1 rounded-lg border p-1.5 text-left transition",
                                  checked
                                    ? "border-white/35 bg-white/[0.06]"
                                    : "border-white/10 bg-black/30 opacity-75 hover:border-white/30 hover:bg-white/[0.06] hover:opacity-100",
                                )}
                              >
                                <span className="relative h-16 w-full overflow-hidden rounded-md border border-white/10 bg-black/40">
                                  {a.image_url ? (
                                    // eslint-disable-next-line @next/next/no-img-element
                                    <img
                                      src={a.image_url}
                                      alt={a.name}
                                      className="h-full w-full object-cover"
                                    />
                                  ) : null}
                                  <span className="absolute left-1 top-1">
                                    <CheckMark checked={checked} />
                                  </span>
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
                    {UPLOAD_KINDS.map((k) => (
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
                        style={
                          kind === k.id ? { backgroundColor: ACCENT } : undefined
                        }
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
                      placeholder={
                        file
                          ? tr("имя для {name}", { name: file.name })
                          : tr("имя рефа в монтаже")
                      }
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
                      {busy ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : null}
                      {tr("приложить")}
                    </button>
                  </div>
                </div>
                <p className="mt-2 text-[10px] leading-snug text-white/30">
                  {tr("Выбор действует на весь кадр. Снятые рефы не удаляются — их можно вернуть тем же чекбоксом.")}
                </p>
              </div>
            </div>
          </div>,
          document.body,
        )
      : null;

  return (
    <>
      <button
        type="button"
        title={label}
        aria-label={label}
        disabled={disabled}
        onClick={(e) => {
          e.preventDefault();
          e.stopPropagation();
          setOpen(true);
        }}
        className="absolute right-1.5 top-1.5 z-30 inline-flex h-6 min-w-6 items-center justify-center gap-1 rounded-md border border-white/20 bg-black/70 px-1.5 text-[9px] font-medium text-white/80 shadow-lg backdrop-blur transition hover:border-white/50 hover:bg-black/85 hover:text-white disabled:opacity-40"
      >
        <Images className="h-3.5 w-3.5" />
        <span className="leading-none">{count}</span>
      </button>
      {modal}
    </>
  );
}
