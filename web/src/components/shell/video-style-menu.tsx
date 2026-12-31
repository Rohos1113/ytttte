"use client";

import { useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Box, ChevronDown, Eye, Loader2, MapPin, Palette, Pencil, Save, Upload, Users } from "lucide-react";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { errorMessageFromUnknown } from "@/lib/error-message";
import { useFormat, useT } from "@/i18n/provider";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";

const control = "h-10 rounded-xl border border-white/10 bg-white/[0.04] px-3 text-sm text-zinc-200 outline-none transition hover:border-white/25 focus:border-teal-400 disabled:opacity-40";

export function VideoStyleMenu({ projectId }: { projectId: number }) {
  const t = useT("shell");
  const [open, setOpen] = useState(false);
  const project = useQuery({ queryKey: ["project", projectId], queryFn: () => api.getProject(projectId!), enabled: open && projectId != null });
  const choices = (project.data?.meta?.video_style_prompts || {}) as Record<string, { step: string; name: string }>;
  return <>
    <button type="button" aria-label={t("Стиль ролика")} aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen(true)} className="flex h-8 w-[114px] items-center justify-between gap-1 rounded-lg border border-teal-400/35 bg-[#102b28] px-1.5 text-teal-200 shadow-[0_2px_11px_#14b8a625] transition hover:border-teal-300/70 hover:bg-[#173c36] max-md:h-10">
      <Palette className="h-3.5 w-3.5 shrink-0" strokeWidth={1.6} /><span className="whitespace-nowrap text-[10px] font-semibold">{t("Стиль ролика")}</span><ChevronDown className="h-2.5 w-2.5 shrink-0 opacity-60" />
    </button>
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent className="flex max-h-[92vh] w-[calc(100vw-32px)] max-w-[1180px] flex-col gap-0 overflow-hidden rounded-3xl border-white/10 bg-[#101716] p-0" overlayClassName="bg-black/70">
        <div className="flex shrink-0 items-center gap-3 border-b border-emerald-400/10 bg-teal-500/[0.05] px-5 py-3 pr-12">
          <Palette className="h-5 w-5 shrink-0 text-teal-300" />
          <DialogTitle className="text-lg font-semibold text-white">{t("Стиль ролика")}</DialogTitle>
          <DialogDescription className="min-w-0 truncate text-xs text-zinc-400">{project.data?.title || project.data?.slug || t("Ролик №{id}", { id: projectId })}</DialogDescription>
        </div>
        <div className="min-h-0 overflow-y-auto p-4 sm:p-5">
          {projectId && project.isError ? <p role="alert" className="text-rose-300">{errorMessageFromUnknown(project.error)}</p> : null}
          {open && projectId && project.data ? <div key={projectId} className="space-y-6">
            <FilePrompt title={t("Общий промт стиля")} description={t("Дополнительная инструкция для соответствующих LLM-нод ролика.")} category="general" activeName={choices.general?.name} projectId={projectId} prominent icon={<Palette className="h-5 w-5" />} />
            <div><div className="mb-4 flex items-center gap-3"><h3 className="text-lg font-medium text-white">{t("Промты элементов")}</h3><div className="h-px flex-1 bg-white/8" /></div>
              <div className="grid items-start gap-4 lg:grid-cols-3">
                <FilePrompt title={t("Персонажи")} description={t("Прикладывается к запросу LLM-ноды «Персонажи».")} category="characters" activeName={choices.characters?.name} projectId={projectId} icon={<Users className="h-5 w-5" />} />
                <FilePrompt title={t("Локации")} description={t("Прикладывается к запросу LLM-ноды «Локации».")} category="locations" activeName={choices.locations?.name} projectId={projectId} icon={<MapPin className="h-5 w-5" />} />
                <FilePrompt title={t("Предметы")} description={t("Прикладывается к запросу LLM, описывающему предметы.")} category="items" activeName={choices.items?.name} projectId={projectId} icon={<Box className="h-5 w-5" />} />
              </div>
            </div>
            <p className="text-xs leading-relaxed text-zinc-500">{t("Выбор промта сохраняется отдельно для ролика. Изменённый текст сохраняется как новый вариант библиотеки. Промты дополняют задания соответствующих LLM-нод при следующем запуске.")}</p>
          </div> : projectId && !project.isError ? <div className="flex items-center justify-center gap-3 py-20 text-zinc-400"><Loader2 className="h-5 w-5 animate-spin" />{t("Загружаем промты…")}</div> : <div className="py-16 text-center text-zinc-400">{t("Сначала откройте ролик, затем нажмите «Стиль».")}</div>}
        </div>
      </DialogContent>
    </Dialog>
  </>;
}

function FilePrompt({ title, description, category, activeName, projectId, prominent, icon }: { title: string; description: string; category: string; activeName?: string; projectId: number; prominent?: boolean; icon: React.ReactNode }) {
  const t = useT("shell");
  const fmt = useFormat();
  const qc = useQueryClient();
  const step = "excel_gpt";
  const files = useQuery({ queryKey: ["prompt-files", step], queryFn: () => api.listPromptFiles(step) });
  const [selected, setSelected] = useState<string | null>(null);
  const name = selected ?? activeName ?? "";
  const body = useQuery({ queryKey: ["video-style-text", step, name, projectId], queryFn: () => api.getPromptFile(step, name, { projectId }), enabled: !!name });
  const [draft, setDraft] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const refresh = async () => { await Promise.all(["project", "prompt-resolve", "prompt-files", "node-active-prompt", "video-style-text"].map((key) => qc.invalidateQueries({ queryKey: [key] }))); };
  const bind = async (variant: string) => {
    const current = await api.getProject(projectId);
    const choices = (current.meta.video_style_prompts || {}) as Record<string, { step: string; name: string }>;
    await api.patchProject(projectId, { meta: { video_style_prompts: { ...choices, [category]: { step, name: variant } } } });
  };
  const run = async (action: () => Promise<void>) => { setBusy(true); try { await action(); await refresh(); } catch (e) { toast.error(errorMessageFromUnknown(e)); } finally { setBusy(false); } };
  const text = draft ?? body.data?.content ?? "";
  return <section className={`rounded-2xl border p-5 ${prominent ? "border-teal-400/25 bg-teal-500/[0.06]" : "border-white/10 bg-white/[0.025]"}`}>
    <div className="mb-2 flex items-center gap-2.5 text-teal-300">{icon}<h3 className="text-lg font-semibold text-white">{title}</h3></div>
    <p className="mb-4 min-h-10 text-xs leading-5 text-zinc-400">{description}</p>
    <label className="mb-2 block text-xs text-zinc-500" htmlFor={`style-select-${category}`}>{t("Выбор промта")}</label>
    <div className={`grid gap-2 ${prominent ? "sm:grid-cols-[1fr_auto]" : ""}`}>
      <select id={`style-select-${category}`} className={`${control} w-full min-w-0 bg-[#15201e]`} value={name} disabled={busy || files.isLoading} onChange={(e) => { const variant = e.target.value; void run(async () => { await bind(variant); setSelected(variant); setDraft(null); setEditing(false); toast.success(t("{title}: промт сохранён", { title })); }); }}>
        <option value="">{t("Без дополнительного промта")}</option>
        {name && !files.data?.some((f) => f.name === name) && <option value={name}>{name}</option>}
        {files.data?.map((f) => <option key={f.name} value={f.name}>{f.name}</option>)}
      </select>
      <button type="button" className={`${control} flex items-center justify-center gap-2`} disabled={busy} onClick={() => input.current?.click()}><Upload className="h-4 w-4" />{t("Загрузить промт")}</button>
    </div>
    <input ref={input} type="file" accept=".txt,.md,text/plain,text/markdown" className="hidden" aria-label={t("Загрузить промт: {title}", { title })} onChange={(e) => { const file = e.target.files?.[0]; e.target.value = ""; if (!file) return; void run(async () => { if (file.size > 1024 * 1024) throw new Error(t("Размер промта не должен превышать 1 МБ")); const unique = `${file.name.replace(/\.(md|txt)$/i, "")}_${Date.now()}`; const info = await api.uploadPromptFile(step, file, unique); await bind(info.name); setSelected(info.name); setDraft(null); toast.success(t("Промт загружен и выбран")); }); }} />
    {files.isError || body.isError ? <p role="alert" className="mt-3 text-xs text-rose-300">{errorMessageFromUnknown(files.error || body.error)}</p> : null}
    <div className="mt-4 flex items-center justify-between gap-2"><span className="flex items-center gap-1.5 text-xs text-zinc-500"><Eye className="h-3.5 w-3.5" />{fmt.number(text.length)} {t("симв.")}</span><button type="button" className="flex items-center gap-1.5 text-xs text-teal-300 hover:text-teal-200 disabled:opacity-40" disabled={busy} onClick={() => setEditing((v) => !v)}><Pencil className="h-3.5 w-3.5" />{editing ? t("Просмотреть") : t("Изменить")}</button></div>
    <textarea aria-label={t("{title}: текст промта", { title })} readOnly={!editing} value={text} onChange={(e) => setDraft(e.target.value)} placeholder={body.isLoading ? t("Загрузка промта…") : t("Выберите или загрузите промт")} className={`mt-2 w-full resize-y rounded-xl border border-white/8 bg-black/25 p-3 text-[13px] leading-6 text-zinc-300 outline-none focus:border-teal-400/50 ${prominent ? "h-40" : "h-52"}`} />
    {editing && <button type="button" disabled={busy || draft == null || !text.trim()} className={`${control} mt-3 flex w-full items-center justify-center gap-2 border-teal-400/30 bg-teal-500/15 text-teal-200`} onClick={() => void run(async () => { const next = `${name.replace(/\.(md|txt)$/i, "") || "style"}_${Date.now()}`; await api.savePromptFile(step, next, text); await bind(next); setSelected(next); setDraft(null); setEditing(false); toast.success(t("Новый вариант сохранён и выбран")); })}>{busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}{t("Сохранить промт")}</button>}
  </section>;
}
