"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, History, Loader2, RefreshCw, Sun } from "lucide-react";
import { toast } from "sonner";
import { api } from "@/lib/api";
import type { LitFrameItem, LitImageVersion, LitLocationItem } from "@/lib/light-types";
import { errorMessageFromUnknown } from "@/lib/error-message";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import { useT } from "@/i18n/provider";

function LightState({ state, stale, error }: { state: string; stale: boolean; error?: string | null }) {
  const t = useT("canvas");
  const ok = state === "ready";
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <span
        className={cn(
          "text-[10px]",
          ok ? "text-emerald-300" : stale ? "text-amber-300" : "text-muted-foreground",
        )}
      >
        {ok
          ? t("Готово")
          : stale
            ? t("Устарело")
            : state === "no_profile"
              ? t("Нет профиля")
              : state === "no_location_light"
                ? t("Нужна локация со светом")
                : t("Не сгенерировано")}
      </span>
      {error ? <span className="text-[10px] leading-snug text-amber-300/90">{error}</span> : null}
    </div>
  );
}

function LightImages({
  baseUrl,
  litUrl,
  title,
}: {
  baseUrl: string;
  litUrl: string | null;
  title: string;
}) {
  const t = useT("canvas");
  return (
    <div className="grid grid-cols-2 gap-1.5">
      <div className="flex min-w-0 flex-col gap-1">
        <span className="text-[9px] uppercase tracking-wide text-muted-foreground">{t("База")}</span>
        <a href={baseUrl} target="_blank" rel="noreferrer" className="block overflow-hidden rounded-lg border border-white/10 bg-black/40" title={t("Открыть базовое изображение")}>
          <img src={baseUrl} alt={t("{title} — база", { title })} className="block h-auto w-full object-contain" loading="lazy" />
        </a>
      </div>
      <div className="flex min-w-0 flex-col gap-1">
        <span className="text-[9px] uppercase tracking-wide text-muted-foreground">{t("Свет")}</span>
        {litUrl ? (
          <a href={litUrl} target="_blank" rel="noreferrer" className="block overflow-hidden rounded-lg border border-white/10 bg-black/40" title={t("Открыть изображение со светом")}>
            <img src={litUrl} alt={t("{title} — свет", { title })} className="block h-auto w-full object-contain" loading="lazy" />
          </a>
        ) : (
          <div className="flex min-h-24 items-center justify-center rounded-lg border border-dashed border-white/10 text-[11px] text-white/40">
            {t("Нет света")}
          </div>
        )}
      </div>
    </div>
  );
}

type LightHistoryKind = "locations" | "frames";

function lightVersionWhen(value?: string | null): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function LightHistoryDialog({
  projectId,
  kind,
  unitKey,
  label,
  versions,
  open,
  onOpenChange,
}: {
  projectId: number;
  kind: LightHistoryKind;
  unitKey: string;
  label: string;
  versions: LitImageVersion[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const t = useT("canvas");
  const qc = useQueryClient();
  const select = useMutation({
    mutationFn: (version: LitImageVersion) =>
      kind === "locations"
        ? api.selectLitLocation(projectId, unitKey, {
            image_path: version.image_path,
            image_sha256: version.image_sha256,
          })
        : api.selectLitFrame(projectId, unitKey, {
            image_path: version.image_path,
            image_sha256: version.image_sha256,
          }),
    onSuccess: () => {
      toast.success(t("Версия выбрана текущей"));
      if (kind === "locations") {
        void qc.invalidateQueries({ queryKey: ["light-locations", projectId] });
        void qc.invalidateQueries({ queryKey: ["light-frames", projectId] });
      } else {
        void qc.invalidateQueries({ queryKey: ["light-frames", projectId] });
      }
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[88vh] w-[min(1100px,96vw)] max-w-none overflow-hidden">
        <DialogHeader>
          <DialogTitle>{t("История картинки: {label}", { label })}</DialogTitle>
        </DialogHeader>
        <div className="max-h-[74vh] overflow-y-auto pr-1">
          <p className="mb-3 text-[12px] text-muted-foreground">
            {t("Все сохранённые версии. Выбранная версия становится текущей; профиль и настройки не меняются.")}
          </p>
          {versions.length === 0 ? (
            <p className="py-6 text-center text-[13px] text-white/50">{t("Версий пока нет")}</p>
          ) : (
            <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
              {versions.map((version, index) => (
                <div
                  key={version.image_path}
                  className={cn(
                    "flex min-w-0 flex-col gap-2 rounded-xl border bg-black/30 p-2",
                    version.active ? "border-emerald-400/40" : "border-white/10",
                  )}
                >
                  <a href={version.preview_url} target="_blank" rel="noreferrer" className="block overflow-hidden rounded-lg border border-white/10 bg-black/40">
                    <img
                      src={version.preview_url}
                      alt={t("Версия {n} — {label}", { n: index + 1, label })}
                      className="block h-auto w-full object-contain"
                      loading="lazy"
                    />
                  </a>
                  <div className="flex flex-wrap items-center gap-1.5 text-[9px]">
                    <span className="rounded-full bg-white/10 px-1.5 py-0.5 text-white/80">
                      {version.active ? t("текущая") : t("версия {n}", { n: index + 1 })}
                    </span>
                    {version.selected ? (
                      <span className="rounded-full bg-sky-400/15 px-1.5 py-0.5 text-sky-200">{t("выбрана")}</span>
                    ) : null}
                    {!version.coherent ? (
                      <span className="rounded-full bg-amber-400/15 px-1.5 py-0.5 text-amber-200">{t("устарела")}</span>
                    ) : null}
                  </div>
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[10px] text-muted-foreground">
                    <span>{lightVersionWhen(version.created_at)}</span>
                    {version.profile_revision ? (
                      <span>{t("свет rev {rev}", { rev: version.profile_revision })}</span>
                    ) : null}
                  </div>
                  <div className="flex items-center justify-between gap-2">
                    {!version.active ? (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-7 gap-1.5 text-[11px]"
                        disabled={select.isPending}
                        onClick={() => select.mutate(version)}
                      >
                        {select.isPending && select.variables?.image_path === version.image_path ? (
                          <Loader2 className="h-3 w-3 animate-spin" />
                        ) : null}
                        {t("сделать текущей")}
                      </Button>
                    ) : (
                      <span className="text-[10px] text-emerald-300/90">{t("показывается в ноде")}</span>
                    )}
                    <a
                      className="ml-auto text-[10px] text-amber-200/80 underline-offset-2 hover:underline"
                      href={version.preview_url}
                      target="_blank"
                      rel="noreferrer"
                    >
                      <ExternalLink className="inline h-3 w-3" /> PNG
                    </a>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}

export function LightProfilesView({ projectId }: { projectId: number }) {
  const t = useT("canvas");
  const q = useQuery({
    queryKey: ["light-profiles", projectId],
    queryFn: () => api.getLightProfiles(projectId),
    refetchInterval: 15_000,
  });
  const items = q.data?.locations ?? [];
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto pr-1 pb-4">
      <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
        <Sun className="h-3.5 w-3.5 text-amber-300" />
        <span>{t("{n} локаций · один профиль на локацию", { n: q.data?.count ?? 0 })}</span>
        {q.isFetching ? <Loader2 className="h-3 w-3 animate-spin" /> : null}
      </div>
      {q.isError ? <p className="text-[13px] text-rose-300">{errorMessageFromUnknown(q.error)}</p> : null}
      {!q.isLoading && items.length === 0 ? (
        <p className="px-1 text-[13px] text-white/50">
          {t("Профилей пока нет. Запустите текстовую ноду «Свет и эффекты» — она рассчитает свет и эффекты по каждой локации.")}
        </p>
      ) : null}
      <div className="grid grid-cols-2 gap-3">
        {items.map((item) => (
          <div key={item.location_id} className="flex min-w-0 flex-col gap-2 rounded-xl border border-white/10 bg-black/25 p-2.5">
            <div className="flex items-center justify-between gap-2">
              <span className="min-w-0 truncate font-mono text-[10px] text-white/70" title={item.location_id}>{item.location_id}</span>
              <span className="shrink-0 text-[9px] text-muted-foreground">rev {item.revision}</span>
            </div>
            <div className="rounded-lg border border-amber-400/15 bg-amber-400/5 p-2">
              <div className="mb-1 text-[9px] font-semibold uppercase tracking-wide text-amber-200/80">{t("Освещение")}</div>
              <p className="text-[11.5px] leading-snug text-white/85">{item.lighting}</p>
            </div>
            <div className="rounded-lg border border-white/10 bg-white/[0.03] p-2">
              <div className="mb-1 text-[9px] font-semibold uppercase tracking-wide text-white/45">{t("Эффекты")}</div>
              <p className="text-[11.5px] leading-snug text-white/75">{item.effects || t("Без дополнительных эффектов")}</p>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function LitLocationsView({ projectId, nodeKey }: { projectId: number; nodeKey?: string | null }) {
  const t = useT("canvas");
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["light-locations", projectId],
    queryFn: () => api.listLitLocations(projectId),
    refetchInterval: 12_000,
  });
  const items = q.data?.items ?? [];
  const [historyCode, setHistoryCode] = useState<string | null>(null);
  const historyItem = historyCode ? (items.find((item) => item.code === historyCode) ?? null) : null;
  const regen = useMutation({
    mutationFn: (item: LitLocationItem) => api.regenerateLitLocation(projectId, item.code, nodeKey),
    onSuccess: () => {
      toast.success(t("Локация со светом перерисована"));
      void qc.invalidateQueries({ queryKey: ["light-locations", projectId] });
      void qc.invalidateQueries({ queryKey: ["light-frames", projectId] });
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto pr-1 pb-4">
      <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
        <Sun className="h-3.5 w-3.5 text-amber-300" />
        <span>
          {t("{ready} со светом · {total} локаций", {
            ready: q.data?.ready ?? 0,
            total: q.data?.total ?? items.length,
          })}
          {q.data?.stale ? " · " + t("{n} устарело", { n: q.data.stale }) : ""}
        </span>
        {q.isFetching ? <Loader2 className="h-3 w-3 animate-spin" /> : null}
      </div>
      {q.isError ? <p className="text-[13px] text-rose-300">{errorMessageFromUnknown(q.error)}</p> : null}
      {!q.isLoading && items.length === 0 ? (
        <p className="px-1 text-[13px] text-white/50">{t("Готовых базовых локаций пока нет. Сначала выполните ноду «Локации».")}</p>
      ) : null}
      <div className="grid grid-cols-2 gap-3">
        {items.map((item) => (
          <div key={item.code} className="flex min-w-0 flex-col gap-2 rounded-xl border border-white/10 bg-black/25 p-2.5">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="truncate text-[12px] font-medium text-white/90" title={item.name}>{item.name}</div>
                <div className="truncate font-mono text-[9px] text-white/40" title={item.location_id}>{item.code}</div>
              </div>
              <LightState state={item.state} stale={item.stale} error={item.error} />
            </div>
            <LightImages baseUrl={item.base_preview_url} litUrl={item.preview_url} title={item.name} />
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                variant="outline"
                className="h-7 gap-1.5 text-[11px]"
                disabled={regen.isPending || !item.profile?.profile_sha}
                title={item.profile?.profile_sha ? t("Перерисовать локацию с текущим светом") : t("Сначала рассчитайте профиль света")}
                onClick={() => regen.mutate(item)}
              >
                {regen.isPending && regen.variables?.code === item.code ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
                {t("Перерисовать")}
              </Button>
              <span className="text-[10px] text-muted-foreground">{t("свет rev {rev}", { rev: item.profile?.revision ?? "—" })}</span>
              {item.versions && item.versions.length > 0 ? (
                <Button
                  size="sm"
                  variant="outline"
                  className="h-7 gap-1.5 text-[11px]"
                  title={t("История картинки: все версии и выбор любой на замену")}
                  onClick={() => setHistoryCode(item.code)}
                >
                  <History className="h-3.5 w-3.5" />
                  {t("История")}
                  <span className="text-[10px] text-muted-foreground">{item.versions.length}</span>
                </Button>
              ) : null}
              {item.preview_url ? (
                <a className="ml-auto text-[10px] text-amber-200/80 underline-offset-2 hover:underline" href={item.preview_url} target="_blank" rel="noreferrer">
                  <ExternalLink className="inline h-3 w-3" /> PNG
                </a>
              ) : null}
            </div>
          </div>
        ))}
      </div>
      <LightHistoryDialog
        projectId={projectId}
        kind="locations"
        unitKey={historyItem?.code ?? historyCode ?? ""}
        label={historyItem?.name ?? historyCode ?? ""}
        versions={historyItem?.versions ?? []}
        open={historyCode !== null}
        onOpenChange={(open) => {
          if (!open) setHistoryCode(null);
        }}
      />
    </div>
  );
}

export function LitFramesView({ projectId, nodeKey }: { projectId: number; nodeKey?: string | null }) {
  const t = useT("canvas");
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["light-frames", projectId],
    queryFn: () => api.listLitFrames(projectId),
    refetchInterval: 12_000,
  });
  const items = q.data?.items ?? [];
  const [historyShot, setHistoryShot] = useState<string | null>(null);
  const historyItem = historyShot ? (items.find((item) => item.shot_id === historyShot) ?? null) : null;
  const regen = useMutation({
    mutationFn: (item: LitFrameItem) => api.regenerateLitFrame(projectId, item.shot_id, nodeKey),
    onSuccess: () => {
      toast.success(t("Кадр со светом перерисован"));
      void qc.invalidateQueries({ queryKey: ["light-frames", projectId] });
      void qc.invalidateQueries({ queryKey: ["light-locations", projectId] });
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto pr-1 pb-4">
      <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
        <Sun className="h-3.5 w-3.5 text-amber-300" />
        <span>
          {t("{ready} со светом · {total} кадров", {
            ready: q.data?.ready ?? 0,
            total: q.data?.total ?? items.length,
          })}
          {q.data?.stale ? " · " + t("{n} устарело", { n: q.data.stale }) : ""}
        </span>
        {q.isFetching ? <Loader2 className="h-3 w-3 animate-spin" /> : null}
      </div>
      {q.isError ? <p className="text-[13px] text-rose-300">{errorMessageFromUnknown(q.error)}</p> : null}
      {!q.isLoading && items.length === 0 ? (
        <p className="px-1 text-[13px] text-white/50">{t("Готовых кадров из «Картинок» пока нет.")}</p>
      ) : null}
      <div className="grid grid-cols-2 gap-3">
        {items.map((item) => (
          <div key={item.shot_id} className="flex min-w-0 flex-col gap-2 rounded-xl border border-white/10 bg-black/25 p-2.5">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="truncate font-mono text-[12px] font-medium text-white/90" title={item.shot_id}>{item.shot_id}</div>
                <div className="truncate text-[9px] text-white/40" title={item.location_id}>{item.location_id || t("локация не определена")}</div>
              </div>
              <LightState state={item.state} stale={item.stale} error={item.error} />
            </div>
            <LightImages baseUrl={item.base_preview_url} litUrl={item.preview_url} title={item.shot_id} />
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                variant="outline"
                className="h-7 gap-1.5 text-[11px]"
                disabled={regen.isPending || Boolean(item.error)}
                title={item.error || t("Перерисовать кадр с текущим светом локации")}
                onClick={() => regen.mutate(item)}
              >
                {regen.isPending && regen.variables?.shot_id === item.shot_id ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
                {t("Перерисовать")}
              </Button>
              <span className="text-[10px] text-muted-foreground">
                {item.profile ? t("свет rev {rev}", { rev: item.profile.revision }) : t("профиль не готов")}
              </span>
              {item.versions && item.versions.length > 0 ? (
                <Button
                  size="sm"
                  variant="outline"
                  className="h-7 gap-1.5 text-[11px]"
                  title={t("История картинки: все версии и выбор любой на замену")}
                  onClick={() => setHistoryShot(item.shot_id)}
                >
                  <History className="h-3.5 w-3.5" />
                  {t("История")}
                  <span className="text-[10px] text-muted-foreground">{item.versions.length}</span>
                </Button>
              ) : null}
              {item.preview_url ? (
                <a className="ml-auto text-[10px] text-amber-200/80 underline-offset-2 hover:underline" href={item.preview_url} target="_blank" rel="noreferrer">
                  <ExternalLink className="inline h-3 w-3" /> PNG
                </a>
              ) : null}
            </div>
          </div>
        ))}
      </div>
      <LightHistoryDialog
        projectId={projectId}
        kind="frames"
        unitKey={historyItem?.shot_id ?? historyShot ?? ""}
        label={historyItem?.shot_id ?? historyShot ?? ""}
        versions={historyItem?.versions ?? []}
        open={historyShot !== null}
        onOpenChange={(open) => {
          if (!open) setHistoryShot(null);
        }}
      />
    </div>
  );
}
