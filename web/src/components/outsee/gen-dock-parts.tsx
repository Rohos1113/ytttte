"use client";

/**
 * Детали дока «Генерация» в стиле outsee.io/create (новый дизайн):
 * — квадратные плитки референсов с номером внутри категории и меткой типа
 *   (фото / видео / аудио), счётчики вида «Фото 2/9»;
 * — меню вставки референса по «@» с фактическими именами вложений;
 * — сегментные переключатели Seedance: Omni / Первый+Последний, Fast / Quality;
 * — чип параметра (иконка + значение + шеврон) и панель предпросмотра модели.
 *
 * Акцент один: GEN_ACCENT (изумрудный студии). Все остальные цвета — существующая
 * тёмная палитра окна генерации.
 */

import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  ChevronDown,
  Clock,
  Eye,
  Film,
  Hash,
  ImageIcon,
  Layers,
  Loader2,
  Maximize2,
  Mic,
  Music,
  Plus,
  Power,
  RotateCcw,
  SlidersHorizontal,
  Type,
  Volume2,
  VolumeX,
  X,
} from "lucide-react";
import type { KieField } from "@/lib/api";
import {
  durationNumbers,
  formatSettingChip,
  modelSettingValue,
  settingIsOn,
  type ModelSettingDescriptor,
  type ModelSettingIcon,
} from "@/lib/model-settings";
import { cn } from "@/lib/utils";
import { useT } from "@/i18n/provider";

/** Изумрудный акцент студии; им помечены активные элементы окна генерации. */
export const GEN_ACCENT = "#2dd4bf";

export type RefKind = "image" | "video" | "audio";

export type GenRef = {
  /** Уникальный ключ: `<field>:<index>`. */
  id: string;
  /** Имя поля KIE-модели, из которого пришёл референс. */
  field: string;
  url: string;
  /** Фактическое имя (имя загруженного файла), а не «Реф #N». */
  name: string;
  kind: RefKind;
  /** Порядковый номер внутри своей категории, с 1. */
  categoryIndex: number;
  /** Всего слотов в категории (для счётчика «N/M»). */
  categoryMax: number;
};

const KIND_BY_FIELD_KIND: Record<string, RefKind> = {
  images: "image",
  videos: "video",
  audios: "audio",
};

export const REF_KIND_LABEL: Record<RefKind, string> = {
  image: "Фото",
  video: "Видео",
  audio: "Аудио",
};

/** Имя файла без расширения — то, что уходит в промт после «@». */
export function refToken(name: string): string {
  const base = (name || "").split(/[\\/]/).pop() || name || "ref";
  const dot = base.lastIndexOf(".");
  const raw = dot > 0 ? base.slice(0, dot) : base;
  return raw.replace(/\s+/g, "_").slice(0, 40) || "ref";
}

/** Имя из URL, когда файл пришёл ссылкой: последний сегмент пути. */
export function nameFromUrl(url: string): string {
  try {
    const clean = url.split("?")[0] ?? url;
    const seg = clean.split("/").filter(Boolean).pop();
    return seg ? decodeURIComponent(seg) : url;
  } catch {
    return url;
  }
}

export function refKindIcon(kind: RefKind, className = "h-3 w-3") {
  if (kind === "video") return <Film className={className} />;
  if (kind === "audio") return <Music className={className} />;
  return <ImageIcon className={className} />;
}

/**
 * Собирает референсы из значений KIE-модели. Параллельно с URL держим имена:
 * `names[field][i]` — фактическое имя i-го вложения (после загрузки файла).
 */
export function refsFromKieFields(
  fields: KieField[],
  values: Record<string, unknown>,
  names: Record<string, string[]>,
): GenRef[] {
  const out: GenRef[] = [];
  for (const f of fields) {
    const kind = KIND_BY_FIELD_KIND[f.kind];
    if (!kind) continue;
    const raw = values[f.name];
    const urls = Array.isArray(raw) ? raw.filter((u): u is string => typeof u === "string" && !!u) : [];
    const fieldNames = names[f.name] || [];
    urls.forEach((url, i) => {
      out.push({
        id: `${f.name}:${i}`,
        field: f.name,
        url,
        name: fieldNames[i] || nameFromUrl(url),
        kind,
        categoryIndex: i + 1,
        categoryMax: f.max_items ?? 99,
      });
    });
  }
  return out;
}

/** Кадры «первый / последний» в режиме Первый+Последний. */
export function framesFromKieValues(
  fields: KieField[],
  values: Record<string, unknown>,
  names: Record<string, string[]>,
): GenRef[] {
  const out: GenRef[] = [];
  const add = (field: string, kind: RefKind) => {
    const raw = values[field];
    const urls = Array.isArray(raw) ? raw.filter((u): u is string => typeof u === "string" && !!u) : [];
    urls.forEach((url, i) => {
      out.push({
        id: `${field}:${i}`,
        field,
        url,
        name: (names[field] || [])[i] || nameFromUrl(url),
        kind,
        categoryIndex: i + 1,
        categoryMax: 1,
      });
    });
  };
  if (fields.some((f) => f.name === "first_frame_url")) add("first_frame_url", "image");
  if (fields.some((f) => f.name === "last_frame_url")) add("last_frame_url", "image");
  return out;
}

/** Одна квадратная плитка референса: 68×68, номер категории, метка типа, удаление. */
export function RefTile({
  refItem,
  label,
  showNumber = true,
  onRemove,
  onPreview,
}: {
  refItem: GenRef;
  /** Для кадров: подпись под плиткой («Первый кадр» / «Последний кадр»). */
  label?: string;
  /** В режиме кадров номера не рисуем — там важен только смысл слота. */
  showNumber?: boolean;
  onRemove: () => void;
  onPreview?: () => void;
}) {
  const t = useT("outsee");
  const isMedia = refItem.kind !== "image";
  return (
    <div data-ref-tile={refItem.field} data-ref-kind={refItem.kind} data-ref-number={showNumber ? refItem.categoryIndex : ""} className="group relative h-[68px] w-[68px] shrink-0 overflow-hidden rounded-lg ring-1 ring-white/15 transition hover:ring-[#2dd4bf]/50">
      {refItem.kind === "image" ? (
        // eslint-disable-next-line @next/next/no-img-element
        <img src={refItem.url} alt="" className="h-full w-full object-cover" draggable={false} />
      ) : refItem.kind === "video" ? (
        <video
          src={refItem.url}
          muted
          playsInline
          preload="metadata"
          className="h-full w-full object-cover"
          draggable={false}
        />
      ) : (
        <div className="flex h-full w-full flex-col items-center justify-center gap-0.5 bg-[#16161b] text-white/70">
          {refKindIcon(refItem.kind, "h-5 w-5")}
          <span className="max-w-[60px] truncate px-1 text-[8px] leading-tight">
            {refItem.name}
          </span>
        </div>
      )}
      <button
        type="button"
        onClick={onRemove}
        aria-label={t("Убрать референс")}
        title={t("Убрать «{name}»", { name: refItem.name })}
        className="absolute right-0.5 top-0.5 z-10 flex h-4 w-4 items-center justify-center rounded-full bg-black/70 text-white/85 transition hover:bg-red-500/80"
      >
        <X className="h-2.5 w-2.5" />
      </button>
      {label ? (
        <span className="pointer-events-none absolute inset-x-0 bottom-0 truncate bg-black/65 px-1 py-0.5 text-center text-[8px] font-medium leading-tight text-white/90">
          {label}
        </span>
      ) : showNumber ? (
        <span
          className="pointer-events-none absolute bottom-0.5 left-0.5 rounded bg-black/60 px-1 font-mono text-[8px] text-white/90"
          title={`${t(REF_KIND_LABEL[refItem.kind])} ${refItem.categoryIndex}`}
        >
          {refItem.categoryIndex}
        </span>
      ) : null}
      {isMedia && (
        <span className="pointer-events-none absolute bottom-0.5 right-0.5 flex h-3.5 w-3.5 items-center justify-center rounded bg-black/60 text-white/85">
          {refKindIcon(refItem.kind, "h-2.5 w-2.5")}
        </span>
      )}
      {onPreview && (
        <button
          type="button"
          onClick={onPreview}
          aria-label={t("Посмотреть крупно")}
          className="absolute bottom-1.5 right-1.5 z-10 hidden h-5 w-5 items-center justify-center rounded-full bg-black/55 text-white/85 backdrop-blur group-hover:flex"
        >
          <Eye className="h-3 w-3" />
        </button>
      )}
    </div>
  );
}

/** Пунктирная плитка «+ Фото 2/9». */
export function AddTile({
  kind,
  label,
  count,
  max,
  showCount = true,
  busy,
  disabled,
  onClick,
  onDropFiles,
}: {
  kind: RefKind;
  label?: string;
  count: number;
  max: number;
  /** Для аудио и кадров счётчик не нужен — только подпись. */
  showCount?: boolean;
  busy?: boolean;
  disabled?: boolean;
  onClick: () => void;
  onDropFiles?: (files: File[]) => void;
}) {
  const t = useT("outsee");
  const base = label || t(REF_KIND_LABEL[kind]);
  const text = showCount ? `${base} ${count}/${max}` : base;
  return (
    <button
      type="button"
      data-ref-add={kind}
      onClick={onClick}
      disabled={disabled || busy}
      title={
        label
          ? t("Добавить: {label}", { label })
          : t("Добавить {kind} ({count}/{max})", {
              kind: t(REF_KIND_LABEL[kind]).toLowerCase(),
              count,
              max,
            })
      }
      onDragOver={
        onDropFiles
          ? (e) => {
              e.preventDefault();
            }
          : undefined
      }
      onDrop={
        onDropFiles
          ? (e) => {
              e.preventDefault();
              const files = Array.from(e.dataTransfer.files || []);
              if (files.length) onDropFiles(files);
            }
          : undefined
      }
      className={cn(
        "flex h-[68px] w-[68px] shrink-0 flex-col items-center justify-center gap-0.5 rounded-lg border-dashed bg-white/[0.025] text-white/45 transition-colors",
        "border-[1.5px] border-white/10 hover:bg-white/[0.06] hover:text-white/80",
        (disabled || busy) && "cursor-not-allowed opacity-40 hover:bg-white/[0.025]",
      )}
    >
      {busy ? (
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
      ) : (
        <>
          {refKindIcon(kind, "h-3.5 w-3.5")}
          <span className="max-w-[62px] text-center text-[10px] font-medium leading-[1.1]">{text}</span>
        </>
      )}
    </button>
  );
}

/** Группа плиток одной категории + кнопка добавления, если есть место. */
export function RefCategory({
  kind,
  items,
  max,
  busy,
  labels,
  showNumber = true,
  showCount = true,
  addLabel,
  onAddFiles,
  onAddClick,
  onRemove,
  onPreview,
}: {
  kind: RefKind;
  items: GenRef[];
  max: number;
  busy?: boolean;
  /** Для кадров — подписи плиток. */
  labels?: (refItem: GenRef) => string | undefined;
  /** Показывать ли номер внутри категории (у кадров номеров нет). */
  showNumber?: boolean;
  showCount?: boolean;
  /** Подпись пунктирной плитки (по умолчанию «Фото N/M»). */
  addLabel?: string;
  onAddFiles?: (files: File[]) => void;
  onAddClick: () => void;
  onRemove: (refItem: GenRef) => void;
  onPreview?: (refItem: GenRef) => void;
}) {
  if (max <= 0) return null;
  return (
    <>
      {items.map((item) => (
        <RefTile
          key={item.id}
          refItem={item}
          label={labels?.(item)}
          showNumber={showNumber}
          onRemove={() => onRemove(item)}
          onPreview={onPreview ? () => onPreview(item) : undefined}
        />
      ))}
      {items.length < max && (
        <AddTile
          kind={kind}
          label={addLabel}
          count={items.length}
          max={max}
          showCount={showCount}
          busy={busy}
          disabled={items.length >= max}
          onClick={onAddClick}
          onDropFiles={onAddFiles}
        />
      )}
    </>
  );
}

/** Пункт меню «@»: превью, фактическое имя, категория и номер. */
export function MentionMenuItem({
  refItem,
  active,
  onPointerEnter,
  onPick,
}: {
  refItem: GenRef;
  active: boolean;
  onPointerEnter: () => void;
  onPick: () => void;
}) {
  const t = useT("outsee");
  return (
    <button
      type="button"
      onMouseEnter={onPointerEnter}
      onMouseDown={(e) => {
        e.preventDefault();
        onPick();
      }}
      className={cn(
        "flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left transition",
        active ? "bg-[#2dd4bf]/15 text-white" : "text-white/80 hover:bg-white/[0.06]",
      )}
    >
      <span className="flex h-7 w-7 shrink-0 items-center justify-center overflow-hidden rounded-md bg-black/50 ring-1 ring-white/10">
        {refItem.kind === "image" ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={refItem.url} alt="" className="h-full w-full object-cover" />
        ) : (
          refKindIcon(refItem.kind, "h-3.5 w-3.5 text-white/70")
        )}
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[12px] font-medium">{refItem.name}</span>
        <span className="block text-[10px] text-white/40">
          {t(REF_KIND_LABEL[refItem.kind])} · №{refItem.categoryIndex}
        </span>
      </span>
      <span className="shrink-0 rounded bg-white/10 px-1 font-mono text-[9px] text-white/60">
        @{refToken(refItem.name)}
      </span>
    </button>
  );
}

/** Выпадающее меню «@» над полем промта. */
export function MentionMenu({
  open,
  items,
  activeIndex,
  onHover,
  onPick,
  emptyHint,
}: {
  open: boolean;
  items: GenRef[];
  activeIndex: number;
  onHover: (index: number) => void;
  onPick: (refItem: GenRef) => void;
  emptyHint: string;
}) {
  const t = useT("outsee");
  if (!open) return null;
  return (
    <div
      className="absolute bottom-full left-0 right-0 z-[1000] mb-2 overflow-hidden rounded-xl border border-white/15 bg-[#121216]/97 shadow-[0_18px_45px_rgba(0,0,0,0.85)] ring-1 ring-white/10 backdrop-blur-2xl"
      role="listbox"
      aria-label={t("Вставить референс")}
    >
      <div className="flex items-center justify-between border-b border-white/[0.08] px-2.5 py-1.5">
        <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-white/45">
          {t("Референсы")}
        </span>
        <span className="font-mono text-[10px] text-white/35">↑↓ Enter Esc</span>
      </div>
      <div className="max-h-56 overflow-y-auto p-1.5">
        {items.length === 0 ? (
          <div className="px-2 py-3 text-[11px] leading-relaxed text-white/45">{emptyHint}</div>
        ) : (
          items.map((item, i) => (
            <MentionMenuItem
              key={item.id}
              refItem={item}
              active={i === activeIndex}
              onPointerEnter={() => onHover(i)}
              onPick={() => onPick(item)}
            />
          ))
        )}
      </div>
    </div>
  );
}

/** Сегментированный переключатель в стиле нового дизайна (пилюли). */
export function SegmentedPills<T extends string>({
  options,
  value,
  onChange,
  ariaLabel,
}: {
  options: { id: T; label: string; icon?: ReactNode; title?: string }[];
  value: T;
  onChange: (id: T) => void;
  ariaLabel?: string;
}) {
  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className="inline-flex items-center gap-0.5 rounded-full border border-white/[0.08] bg-white/[0.04] p-0.5"
    >
      {options.map((o) => {
        const active = o.id === value;
        return (
          <button
            key={o.id}
            type="button"
            role="tab"
            aria-selected={active}
            title={o.title || o.label}
            onClick={() => onChange(o.id)}
            className={cn(
              "inline-flex items-center gap-1 whitespace-nowrap rounded-full border border-transparent px-3 py-1 text-[11px] font-medium transition-all",
              active
                ? "bg-[#2dd4bf]/15 text-[#2dd4bf] shadow-[inset_0_0_0_1px_rgba(45,212,191,0.35)]"
                : "text-white/45 hover:text-white/85",
            )}
          >
            {o.icon}
            {o.label}
          </button>
        );
      })}
    </div>
  );
}

/** Чип параметра: иконка + значение + шеврон (умеет и в режим переключателя). */
export function ParamChip({
  icon,
  value,
  title,
  active,
  chevron = true,
  onClick,
}: {
  icon?: ReactNode;
  value: string;
  title?: string;
  active?: boolean;
  chevron?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={title}
      className={cn(
        "inline-flex h-8 items-center gap-1.5 rounded-lg border px-2 text-[11px] font-medium transition",
        active
          ? "border-[#2dd4bf]/50 bg-[#2dd4bf]/12 text-[#2dd4bf]"
          : "border-white/[0.08] bg-white/[0.04] text-white/70 hover:border-white/20 hover:text-white",
      )}
    >
      {icon && <span className="flex h-3 w-3 items-center justify-center opacity-80">{icon}</span>}
      <span className="tabular-nums">{value}</span>
      {chevron && <ChevronDown className="h-3 w-3 opacity-60" />}
    </button>
  );
}

/** Строка «характеристик» модели в панели предпросмотра пикера. */
export function ModelPreviewRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline justify-between gap-2 text-[11px]">
      <span className="shrink-0 text-white/40">{label}</span>
      <span className="min-w-0 truncate text-right font-medium text-white/85">{value}</span>
    </div>
  );
}

/** Плюсик для пунктирных кнопок-плиток (экспорт для единообразия). */
export function PlusGlyph({ className = "h-3.5 w-3.5" }: { className?: string }) {
  return <Plus className={className} />;
}

/** Раздел панели «Параметры»: подпись + содержимое. */
function PaneSection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="mt-3 first:mt-0">
      <p className="mb-1.5 text-[10px] font-semibold uppercase tracking-[0.1em] text-white/40">
        {title}
      </p>
      {children}
    </div>
  );
}

/** Крошечный прямоугольник-превью соотношения сторон. */
function RatioGlyph({ ratio }: { ratio: string }) {
  const [w, h] = ratio.split(":").map((v) => Number(v) || 1);
  const scale = Math.min(16 / (w || 1), 16 / (h || 1));
  return (
    <span
      aria-hidden="true"
      className="inline-block rounded-[2px] border border-current opacity-70"
      style={{
        width: Math.max(6, Math.round((w || 1) * scale)),
        height: Math.max(6, Math.round((h || 1) * scale)),
      }}
    />
  );
}

/** Тумблер «вкл/выкл» для панели параметров. */
function ToggleSwitch({
  on,
  onToggle,
  label,
}: {
  on: boolean;
  onToggle: () => void;
  label: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      title={label}
      onClick={onToggle}
      className={cn(
        "relative h-5 w-9 shrink-0 rounded-full border transition",
        on ? "border-[#2dd4bf]/60 bg-[#2dd4bf]/25" : "border-white/[0.12] bg-white/[0.06]",
      )}
    >
      <span
        className={cn(
          "absolute top-0.5 h-3.5 w-3.5 rounded-full transition-all",
          on ? "left-[18px] bg-[#2dd4bf]" : "left-0.5 bg-white/70",
        )}
      />
    </button>
  );
}

/** Подсказки под разрешением — как в эталоне: у части значений свой пресет. */
const RESOLUTION_HINT: Record<string, string> = {
  "480p": "только Fast",
  "1080p": "только Quality",
  "4k": "только Quality",
  "4K": "только Quality",
};

/** Иконка чипа по смыслу настройки. */
function settingIcon(icon: ModelSettingIcon, value: unknown) {
  switch (icon) {
    case "aspect":
      return <Maximize2 className="h-3 w-3" />;
    case "resolution":
      return <Layers className="h-3 w-3" />;
    case "duration":
      return <Clock className="h-3 w-3" />;
    case "sound":
      return settingIsOn(value) ? <Volume2 className="h-3 w-3" /> : <VolumeX className="h-3 w-3" />;
    case "voice":
      return <Mic className="h-3 w-3" />;
    case "number":
      return <Hash className="h-3 w-3" />;
    case "range":
      return <SlidersHorizontal className="h-3 w-3" />;
    case "toggle":
      return <Power className="h-3 w-3" />;
    case "select":
      return <ChevronDown className="h-3 w-3" />;
    case "text":
    default:
      return <Type className="h-3 w-3" />;
  }
}

/** Общие классы кнопки-опции в панели «Параметры». */
const OPTION_CLASS = (active: boolean) =>
  cn(
    "flex items-center justify-center gap-1.5 rounded-lg border px-2 py-2 text-[11px] font-medium transition",
    active
      ? "border-[#2dd4bf]/55 bg-[#2dd4bf]/12 text-[#2dd4bf]"
      : "border-white/[0.08] bg-white/[0.03] text-white/70 hover:border-white/20 hover:text-white",
  );

/** Один контрол панели: select — сетка кнопок, toggle — тумблер, number — степпер, text — поле. */
function SettingControl({
  descriptor,
  value,
  onChange,
  onOpenVoiceModal,
  formatVoice,
}: {
  descriptor: ModelSettingDescriptor;
  value: unknown;
  onChange: (name: string, v: unknown) => void;
  onOpenVoiceModal?: () => void;
  formatVoice?: (value: unknown) => string;
}) {
  const t = useT("outsee");
  const d = descriptor;

  if (d.kind === "select") {
    const options = d.options ?? [];
    const current = String(value ?? "");
    const isAspect = d.name === "aspect" || d.name === "aspect_ratio";
    const cols = isAspect || options.length > 6 ? "grid-cols-3" : "grid-cols-2";
    return (
      <div className={cn("grid gap-1.5", cols)}>
        {options.map((o) => {
          const active = o.id === current;
          const hint = o.hint ?? (d.name === "resolution" ? RESOLUTION_HINT[o.id] : undefined);
          return (
            <button
              key={o.id}
              type="button"
              {...(isAspect ? { "data-ratio": o.id } : {})}
              {...(d.name === "resolution" ? { "data-resolution": o.id } : {})}
              data-setting-option={o.id}
              onClick={() => onChange(d.name, o.id)}
              className={OPTION_CLASS(active)}
            >
              {isAspect && /^\d+:\d+$/.test(o.id) && <RatioGlyph ratio={o.id} />}
              <span>{t(o.label)}</span>
              {hint && <span className="text-[9px] font-normal text-white/35">{t(hint)}</span>}
            </button>
          );
        })}
      </div>
    );
  }

  if (d.kind === "toggle") {
    const on = settingIsOn(value);
    return (
      <div className="flex items-center justify-between gap-3 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2.5 py-2">
        <span className="text-[11px] leading-tight text-white/75">{t(d.hint || d.label)}</span>
        <ToggleSwitch on={on} label={t(d.label)} onToggle={() => onChange(d.name, !on)} />
      </div>
    );
  }

  if (d.kind === "duration") {
    const current = Number(value);
    return (
      <div className="grid grid-cols-6 gap-1.5">
        {durationNumbers(d).map((n) => {
          const active = Number.isFinite(current) && current === n;
          return (
            <button
              key={n}
              type="button"
              data-duration={n}
              onClick={() => onChange(d.name, d.valueType === "string" ? String(n) : n)}
              className={cn(
                "h-8 rounded-lg border text-[11px] font-medium tabular-nums transition",
                active
                  ? "border-[#2dd4bf]/55 bg-[#2dd4bf]/12 text-[#2dd4bf]"
                  : "border-white/[0.08] bg-white/[0.03] text-white/70 hover:border-white/20 hover:text-white",
              )}
            >
              {n}
              {d.suffix ?? ""}
            </button>
          );
        })}
      </div>
    );
  }

  if (d.kind === "number") {
    const num = Number(value);
    const step = d.step ?? 1;
    const bump = (dir: 1 | -1) => {
      const base = Number.isFinite(num) ? num : Number(d.min ?? 0);
      let next = base + dir * step;
      if (d.min !== undefined) next = Math.max(d.min, next);
      if (d.max !== undefined) next = Math.min(d.max, next);
      onChange(d.name, Number(next.toFixed(6)));
    };
    return (
      <div className="flex items-center gap-1.5">
        <button
          type="button"
          aria-label={t("{label}: меньше", { label: t(d.label) })}
          onClick={() => bump(-1)}
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-white/[0.08] bg-white/[0.03] text-[14px] text-white/70 transition hover:border-white/20 hover:text-white"
        >
          −
        </button>
        <input
          type="number"
          value={Number.isFinite(num) ? String(num) : ""}
          min={d.min}
          max={d.max}
          step={step}
          onChange={(e) => onChange(d.name, e.target.value === "" ? undefined : Number(e.target.value))}
          className="h-8 min-w-0 flex-1 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2 font-mono text-[12px] text-white/90 outline-none focus:border-[#2dd4bf]/50"
        />
        <button
          type="button"
          aria-label={t("{label}: больше", { label: t(d.label) })}
          onClick={() => bump(1)}
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-white/[0.08] bg-white/[0.03] text-[14px] text-white/70 transition hover:border-white/20 hover:text-white"
        >
          +
        </button>
      </div>
    );
  }

  if (d.kind === "range") {
    const raw = Number(value);
    const num = Number.isFinite(raw) ? raw : Number(d.min ?? 0);
    return (
      <div className="flex items-center gap-2">
        <input
          type="range"
          min={d.min ?? 0}
          max={d.max ?? 1}
          step={d.step ?? 0.01}
          value={num}
          onChange={(e) => onChange(d.name, parseFloat(e.target.value))}
          className="h-1.5 flex-1 cursor-pointer appearance-none rounded-lg bg-white/20 accent-[#2dd4bf]"
        />
        <span className="w-10 shrink-0 text-right font-mono text-[11px] text-[#2dd4bf]">
          {num.toFixed(2)}
        </span>
      </div>
    );
  }

  if (d.kind === "voice") {
    return (
      <button
        type="button"
        onClick={onOpenVoiceModal}
        className="inline-flex h-8 w-full items-center gap-1.5 rounded-lg border border-[#2dd4bf]/40 bg-[#2dd4bf]/10 px-2 text-[12px] font-medium text-[#2dd4bf] transition hover:border-[#2dd4bf]/60 hover:bg-[#2dd4bf]/20"
      >
        <Mic className="h-3.5 w-3.5" />
        <span className="min-w-0 flex-1 truncate text-left">
          {formatVoice ? formatVoice(value) : String(value ?? "")}
        </span>
        <ChevronDown className="h-3 w-3 opacity-60" />
      </button>
    );
  }

  return (
    <input
      value={String(value ?? "")}
      onChange={(e) => onChange(d.name, e.target.value)}
      placeholder={d.hint ? t(d.hint) : "—"}
      className="h-8 w-full rounded-lg border border-white/[0.08] bg-white/[0.03] px-2 text-[12px] text-white/85 outline-none placeholder:text-white/25 focus:border-[#2dd4bf]/50"
    />
  );
}

/**
 * Одно окно настроек для ВСЕХ моделей Create (как у Seedance): чипы параметров
 * открывают одну панель «Параметры» с секциями. Внутренности зависят только от
 * списка дескрипторов (lib/model-settings.ts) — KIE и outsee строят его по-своему.
 *
 * Особенности Seedance (Omni/Первый+Последний, Fast/Quality) передаются в
 * `extras` и остаются рядом с чипами.
 */
export function ModelSettingsDock({
  settings,
  values,
  onChange,
  onReset,
  onOpenVoiceModal,
  formatVoice,
  onPanelOpen,
  extras,
}: {
  settings: ModelSettingDescriptor[];
  values: Record<string, unknown>;
  onChange: (name: string, v: unknown) => void;
  /** Сброс параметров к дефолтам модели; без него кнопки «Сбросить» нет. */
  onReset?: () => void;
  /** Голосовое поле — не панель, а модалка библиотеки голосов. */
  onOpenVoiceModal?: () => void;
  /** Как показать выбранный голос; по умолчанию — сырое значение. */
  formatVoice?: (value: unknown) => string;
  /** Перед открытием панели: закрыть пикер модели и чужие выпадашки. */
  onPanelOpen?: () => void;
  extras?: ReactNode;
}) {
  const t = useT("outsee");
  const [open, setOpen] = useState(false);
  const boxRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const togglePanel = () => {
    setOpen((v) => {
      if (!v) onPanelOpen?.();
      return !v;
    });
  };

  const sections: { title: string; items: ModelSettingDescriptor[] }[] = [];
  for (const d of settings) {
    const last = sections[sections.length - 1];
    if (last && last.title === d.section) last.items.push(d);
    else sections.push({ title: d.section, items: [d] });
  }

  if (!settings.length && !extras) return null;

  return (
    <div className="inline-flex flex-wrap items-center gap-1.5">
      <div ref={boxRef} className="relative inline-flex flex-wrap items-center gap-1.5">
        {settings.map((d) => {
          const value = modelSettingValue(d, values);
          const isVoice = d.kind === "voice";
          const text =
            d.kind === "toggle"
              ? d.icon === "sound"
                ? settingIsOn(value)
                  ? t("Звук вкл")
                  : t("Звук выкл")
                : `${d.label}: ${settingIsOn(value) ? t("вкл") : t("выкл")}`
              : isVoice && formatVoice
                ? formatVoice(value)
                : t(formatSettingChip(d, values));
          return (
            <span key={d.name} data-chip={d.chip}>
              <ParamChip
                icon={settingIcon(d.icon, value)}
                value={text}
                title={t(d.hint || d.label)}
                active={open && !isVoice}
                onClick={isVoice ? () => onOpenVoiceModal?.() : togglePanel}
              />
            </span>
          );
        })}

        {open && (
          <div
            data-params-panel="true"
            className="absolute bottom-full left-0 z-[1000] mb-2 max-h-[70vh] w-[322px] overflow-y-auto rounded-xl border border-white/15 bg-[#121216]/97 p-3 shadow-[0_18px_45px_rgba(0,0,0,0.85)] ring-1 ring-white/10 backdrop-blur-2xl"
          >
            <p className="mb-2 font-mono text-[10px] font-bold uppercase tracking-[0.16em] text-white/45">
              {t("Параметры")}
            </p>

            {sections.map((section) => (
              <PaneSection key={section.title} title={t(section.title)}>
                <div className="space-y-1.5">
                  {section.items.map((d) => (
                    <SettingControl
                      key={d.name}
                      descriptor={d}
                      value={modelSettingValue(d, values)}
                      onChange={onChange}
                      onOpenVoiceModal={onOpenVoiceModal}
                      formatVoice={formatVoice}
                    />
                  ))}
                </div>
              </PaneSection>
            ))}

            <div className="mt-3 flex items-center justify-between border-t border-white/[0.08] pt-2">
              {onReset ? (
                <button
                  type="button"
                  data-action="reset-params"
                  onClick={() => {
                    onReset();
                    setOpen(false);
                  }}
                  className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] text-white/55 transition hover:bg-white/[0.06] hover:text-white"
                >
                  <RotateCcw className="h-3 w-3" />
                  {t("Сбросить")}
                </button>
              ) : (
                <span />
              )}
              <button
                type="button"
                onClick={() => setOpen(false)}
                className="rounded-lg bg-[#2dd4bf]/15 px-2.5 py-1 text-[11px] font-medium text-[#2dd4bf] transition hover:bg-[#2dd4bf]/25"
              >
                {t("Готово")}
              </button>
            </div>
          </div>
        )}
      </div>

      {extras}
    </div>
  );
}
