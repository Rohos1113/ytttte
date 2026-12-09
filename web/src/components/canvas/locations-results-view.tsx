"use client";

import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createPortal } from "react-dom";
import { Download, Maximize2, RefreshCw, ScrollText, X, Plus, Upload, Trash2, Save, Loader2 } from "lucide-react";
import { listLocations, locationStateLabel, locationsSelectedReady, locationSheetPanels, locationSheetLabel, LOCATION_SHEET_POSITIONS, addLocation, saveLocation, regenerateLocation, uploadLocation, deleteLocation, type LocationImage, type LocationEditable, type LocationSheetPanelView } from "@/lib/locations";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { toast } from "sonner";
import { errorMessageFromUnknown } from "@/lib/error-message";
import { NodeSheetCheckPanel } from "@/components/studio/node-sheet-check-panel";
import { NodeCheckImageOverlay } from "@/components/studio/node-check-image-overlay";

function LocationEditor({ item, projectId, onSaved }: { item: LocationImage; projectId: number; onSaved: () => void }) {
  const initial = item.editable ?? { name: item.name, description: item.description ?? "", prompt: item.selected_prompt ?? "" };
  const [fields, setFields] = useState<LocationEditable>(initial);
  const save = useMutation({ mutationFn: () => saveLocation(projectId, item.code, fields), onSuccess: () => { onSaved(); toast.success("Характеристики локации сохранены"); }, onError: (error) => toast.error(errorMessageFromUnknown(error)) });
  const dirty = fields.name !== initial.name || fields.description !== initial.description || fields.prompt !== initial.prompt;
  return <div className="flex flex-col gap-2">
    <label className="flex flex-col gap-1 text-xs text-white/60">Название<Input value={fields.name} onChange={(event) => setFields({ ...fields, name: event.target.value })} /></label>
    <label className="flex flex-col gap-1 text-xs text-white/60">Описание<Textarea rows={3} value={fields.description} onChange={(event) => setFields({ ...fields, description: event.target.value })} /></label>
    <label className="flex flex-col gap-1 text-xs text-white/60">Промт следующего запуска<Textarea rows={5} value={fields.prompt} onChange={(event) => setFields({ ...fields, prompt: event.target.value })} /></label>
    <Button size="sm" variant="outline" disabled={!dirty || save.isPending} onClick={() => save.mutate()}>{save.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}Сохранить</Button>
  </div>;
}

/** Quadrant captions over ONE sheet; the card keeps a single preview, never four images. */
function SheetPanelLabels({ panels, large = false }: { panels: LocationSheetPanelView[]; large?: boolean }) {
  if (!panels.length) return null;
  const caption = (panel: LocationSheetPanelView) => `${locationSheetLabel(panel)}${panel.repeated_padding ? " · повтор" : ""}`;
  return <div aria-hidden className="pointer-events-none absolute inset-0 z-[1] grid grid-cols-2 grid-rows-2">
    {LOCATION_SHEET_POSITIONS.map((position) => {
      const panel = panels.find((candidate) => candidate.position === position);
      if (!panel) return null;
      return <div key={position} className="relative">
        <span className={`absolute bottom-1 max-w-[calc(100%-8px)] truncate rounded bg-black/75 px-1.5 py-0.5 font-mono leading-none text-white/90 backdrop-blur-sm ${large ? "text-[11px]" : "text-[9px]"} ${position.endsWith("left") ? "left-1" : "right-1"}`} title={caption(panel)}>{large ? caption(panel) : position}</span>
      </div>;
    })}
  </div>;
}

/** Location node-local actions mirror HeroResultsView; accepted source data stays immutable. */
export function LocationsResultsView({ projectId }: { projectId: number }) {
  const query = useQuery({ queryKey: ["locations", projectId], queryFn: () => listLocations(projectId), refetchInterval: 5000, refetchIntervalInBackground: true, refetchOnWindowFocus: "always" });
  const qc = useQueryClient();
  const refresh = () => {
    for (const key of ["locations", "project-assets", "artifacts", "project"]) void qc.invalidateQueries({ queryKey: [key, projectId] });
  };
  const onError = (error: unknown) => { toast.error(errorMessageFromUnknown(error)); refresh(); };
  const add = useMutation({ mutationFn: () => addLocation(projectId, { name: "Новая локация", description: "", prompt: "" }), onSuccess: ({ item }) => { refresh(); setOpenCard(item.code); }, onError });
  const regenerate = useMutation({ mutationFn: (code: string) => regenerateLocation(projectId, code), onSuccess: () => { refresh(); toast.success("Локация перегенерирована"); }, onError });
  const upload = useMutation({ mutationFn: ({ code, file }: { code: string; file: File }) => uploadLocation(projectId, code, file), onSuccess: () => { refresh(); toast.success("Изображение локации загружено"); }, onError });
  const remove = useMutation({ mutationFn: (code: string) => deleteLocation(projectId, code), onSuccess: () => { refresh(); setOpenCard(null); }, onError });
  const [zoom, setZoom] = useState<LocationImage | null>(null);
  const [openCard, setOpenCard] = useState<string | null>(null);
  useEffect(() => {
    if (!zoom) return;
    const close = (event: KeyboardEvent) => { if (event.key === "Escape") setZoom(null); };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [zoom]);
  const iconClass = "flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-white/15 text-white/60 hover:border-white/35 hover:text-white disabled:opacity-50";
  const zoomPanels = zoom ? locationSheetPanels(zoom) : [];
  return <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto pr-1 pb-4">
    <div aria-live="polite" className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
      <span>{locationsSelectedReady(query.data)} из {query.data?.total ?? 0} готовы с текущими настройками</span>
      {query.data?.counts && <span>· в очереди: {query.data.counts.queued} · генерируется: {query.data.counts.running} · ошибки: {query.data.counts.error}</span>}
      {query.data?.progress?.state === "cancelled" && <span>· запуск остановлен</span>}
      {query.data?.progress?.state === "error" && <span className="text-destructive">· запуск с ошибками</span>}
      <div className="ml-auto">
        <NodeSheetCheckPanel projectId={projectId} scope="locations" />
      </div>
      <Button size="icon" variant="ghost" className="h-6 w-6" title="Обновить" aria-label="Обновить локации" disabled={query.isFetching} onClick={() => void query.refetch()}><RefreshCw className="h-3 w-3" /></Button>
      <progress aria-label="Готовые локации с текущими настройками" className="sr-only" value={locationsSelectedReady(query.data)} max={query.data?.total || 1} />
    </div>
    {query.isLoading && <p className="text-sm text-muted-foreground">Загрузка локаций…</p>}
    {query.isError && <p role="alert" className="text-sm text-destructive">Не удалось загрузить локации: {query.error.message}</p>}
    {!query.isLoading && !query.isError && !query.data?.items.length && <p className="text-sm text-muted-foreground">Локаций ещё нет. Запусти ноду «Локации» после подготовки карточек.</p>}
    <div className="grid grid-cols-2 gap-3">
      {query.data?.items.map((item) => {
        const panels = locationSheetPanels(item);
        const sheet = panels.length > 0;
        return <div key={item.code} className="flex flex-col gap-1.5 rounded-xl border border-white/10 bg-black/25 p-2">
        <div className={`relative w-full overflow-hidden rounded-lg border bg-black/40 ${item.exists && item.preview_url ? "border-white/10" : "border-dashed border-white/15"}`} style={item.exists && item.preview_url ? undefined : { aspectRatio: "16 / 9" }}>
          {item.exists && item.preview_url ? <button type="button" className="block w-full cursor-pointer" title={sheet ? "Открыть лист 2×2 на весь экран" : "Открыть на весь экран"} onClick={() => setZoom(item)}>
            <img src={item.preview_url} alt={sheet ? `${item.code} — ${item.name}, лист 2×2 из четырёх ракурсов` : `${item.code} — ${item.name}, вид сверху`} className="block h-auto w-full object-contain" loading="lazy" />
          </button> : <div className="flex h-full w-full flex-col items-center justify-center gap-1 select-none"><span className="text-[13px] uppercase tracking-[0.22em] text-white/30">empty</span><span className="text-[10px] tracking-[0.12em] text-white/20">16:9</span><span className="sr-only">Изображение ещё не создано</span></div>}
          {item.exists && item.preview_url ? <NodeCheckImageOverlay projectId={projectId} scope="locations" code={item.code} /> : null}
          <span className="pointer-events-none absolute right-1.5 top-1.5 z-[2] rounded bg-black/75 px-1.5 py-0.5 font-mono text-[10px] font-medium tracking-wide text-white/90 backdrop-blur-sm" title="ID локации">{item.code}</span>
          <SheetPanelLabels panels={item.exists && item.preview_url ? panels : []} />
        </div>
        <div className="flex items-center gap-1.5">
          <Button size="sm" variant="outline" className="h-7 flex-1 gap-1.5 text-[11px]" aria-expanded={openCard === item.code} onClick={() => setOpenCard((current) => current === item.code ? null : item.code)}><ScrollText className="h-3.5 w-3.5" />Характеристики локации</Button>
          <button type="button" className={iconClass} title="Перегенерировать эту локацию" disabled={(regenerate.isPending && regenerate.variables === item.code) || item.progress?.state === "running"} onClick={() => regenerate.mutate(item.code)}>{regenerate.isPending && regenerate.variables === item.code ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}</button>
          <label className={`${iconClass} cursor-pointer`} title="Загрузить изображение локации"><Upload className="h-3.5 w-3.5" /><input type="file" accept="image/png,image/jpeg,image/webp" className="hidden" disabled={upload.isPending && upload.variables?.code === item.code} onChange={(event) => { const file = event.target.files?.[0]; if (file) upload.mutate({ code: item.code, file }); event.target.value = ""; }} /></label>
          {item.exists && item.preview_url && <a href={item.preview_url} download className={iconClass} title="Скачать" aria-label={`Скачать ${item.code}`}><Download className="h-3.5 w-3.5" /></a>}
          <button type="button" className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-rose-500/30 text-rose-300/80 hover:bg-rose-500/10" title="Удалить локацию" disabled={remove.isPending && remove.variables === item.code} onClick={() => { if (window.confirm(`Скрыть карточку локации ${item.code}? PNG, исходный паспорт и готовые фоны останутся сохранены.`)) remove.mutate(item.code); }}><Trash2 className="h-3.5 w-3.5" /></button>
          <button type="button" className={iconClass} title="Увеличить" aria-label={`Увеличить ${item.code}`} disabled={!item.exists || !item.preview_url} onClick={() => setZoom(item)}><Maximize2 className="h-3.5 w-3.5" /></button>
        </div>
        <p className="text-[10px] text-muted-foreground">{locationStateLabel(item)}{item.exists && item.current_settings_match === false ? " · старое превью" : ""}</p>
        {(item.error || item.progress?.error) && <p role="alert" className="text-[10px] text-destructive">{item.error || item.progress?.error}</p>}
        {openCard === item.code && <div className="space-y-2 rounded-lg border border-white/10 bg-black/30 p-2 text-[11px]">
          <LocationEditor key={item.code} item={item} projectId={projectId} onSaved={refresh} />
          <p>{locationStateLabel(item)}</p>
          {item.exists && item.current_settings_match === false && <p className="text-amber-500">Сохранено с другими настройками. Старое изображение не считается новым готовым результатом.</p>}
          <details open><summary className="cursor-pointer text-zinc-400">{item.exists ? "Промт изображения" : "Промт"}</summary><p className="mt-2 whitespace-pre-wrap break-words">{item.prompt || "Промт ещё не подготовлен"}</p></details>
          {item.current_settings_match === false && item.selected_prompt && item.selected_prompt !== item.prompt && <details><summary className="cursor-pointer text-zinc-400">Промт следующего запуска</summary><p className="mt-2 whitespace-pre-wrap break-words">{item.selected_prompt}</p></details>}
          {sheet && <details open><summary className="cursor-pointer text-zinc-400">Панели листа 2×2</summary>
            <ul className="mt-2 space-y-0.5">
              {panels.map((panel) => <li key={panel.position} className="flex items-baseline justify-between gap-2"><span className="shrink-0 font-mono text-white/70">{panel.position}</span><span className="truncate text-right">{panel.view_id ?? "вид не указан"}{panel.repeated_padding ? " · повтор" : ""}</span></li>)}
            </ul>
            {item.sheet_code && <p className="mt-1 font-mono text-[10px] text-muted-foreground">лист {item.sheet_code}</p>}
            {item.sheets && item.sheets.length > 1 && <p className="mt-1 text-muted-foreground">У локации {item.sheets.length} листа: карточка показывает первый.</p>}
            <p className="mt-1 text-muted-foreground">Отдельную панель выбрать нельзя: правка, загрузка и регенерация действуют на весь лист.</p>
          </details>}
        </div>}
      </div>;
      })}
      <button type="button" title="Добавить локацию" disabled={add.isPending} onClick={() => add.mutate()} className="group flex h-full min-h-[150px] flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed border-white/15 bg-black/20 transition-all duration-200 hover:border-primary/60 hover:bg-primary/5 disabled:opacity-50">{add.isPending ? <Loader2 className="h-10 w-10 animate-spin text-white/50" /> : <Plus className="h-10 w-10 text-white/30 transition-transform group-hover:scale-125" />}<span className="text-[11px] text-white/35">Добавить локацию</span></button>
    </div>
    {zoom?.preview_url && createPortal(<div role="dialog" aria-modal="true" aria-label={zoom.name} className="fixed inset-0 z-[300] flex items-center justify-center bg-black/90 p-4 backdrop-blur-sm" onClick={() => setZoom(null)}>
      <div className="relative" onClick={(event) => event.stopPropagation()}>
        <img src={zoom.preview_url} alt={zoomPanels.length ? `${zoom.name}, лист 2×2 из четырёх ракурсов` : zoom.name} className="max-h-[88vh] max-w-[92vw] rounded-lg object-contain shadow-2xl" />
        <SheetPanelLabels panels={zoomPanels} large />
        <div className="absolute right-2 top-2 flex items-center gap-2">
          <Button size="sm" variant="secondary" className="h-8 gap-1.5 text-xs" asChild><a href={zoom.preview_url} target="_blank" rel="noreferrer"><Maximize2 className="h-3.5 w-3.5" />В новой вкладке</a></Button>
          <Button size="icon" variant="secondary" className="h-8 w-8" asChild><a href={zoom.preview_url} download aria-label="Скачать изображение"><Download className="h-3.5 w-3.5" /></a></Button>
          <Button size="icon" variant="secondary" className="h-8 w-8" aria-label="Закрыть" onClick={() => setZoom(null)}><X className="h-4 w-4" /></Button>
        </div>
      </div>
    </div>, document.body)}
  </div>;
}
