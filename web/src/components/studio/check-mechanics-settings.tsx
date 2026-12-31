"use client";

/** Общие настройки правил проверки и минимальной оценки 0..100. */

import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, Loader2, Pencil, Plus, RotateCcw, Trash2 } from "lucide-react";
import { toast } from "sonner";

import { api } from "@/lib/api";
import type {
  NodeCheckCustomMechanic,
  NodeCheckMechanic,
  NodeCheckPromptResponse,
  NodeCheckResponse,
  NodeCheckScope,
} from "@/lib/types";
import { errorMessageFromUnknown } from "@/lib/error-message";
import { cn } from "@/lib/utils";
import { useT } from "@/i18n/provider";

function ThresholdInput({ value, disabled, label, onSave }: {
  value: number; disabled?: boolean; label: string; onSave: (value: number) => void;
}) {
  const t = useT("studio");
  const [draft, setDraft] = useState(String(value));
  return <input type="number" min={0} max={100} step={1} inputMode="numeric"
    aria-label={label} title={t("Минимальная оценка 0–100")} disabled={disabled}
    value={draft} onChange={(event) => setDraft(event.target.value)}
    onBlur={() => {
      const next = draft.trim() && Number.isFinite(Number(draft))
        ? Math.min(100, Math.max(0, Math.round(Number(draft)))) : value;
      setDraft(String(next));
      if (next !== value) onSave(next);
    }}
    onKeyDown={(event) => { if (event.key === "Enter") event.currentTarget.blur(); }}
    className="h-6 w-14 rounded border border-white/25 bg-black/40 px-1 text-center text-[11px] disabled:opacity-50" />;
}

export function MechanicsSettings({ projectId, scope }: { projectId: number; scope: NodeCheckScope }) {
  const t = useT("studio");
  const queryClient = useQueryClient();
  const [ruleOpen, setRuleOpen] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [adding, setAdding] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const [newRule, setNewRule] = useState("");
  const [newThreshold, setNewThreshold] = useState(80);

  const checkQ = useQuery<NodeCheckResponse>({
    queryKey: ["node-check", projectId, scope],
    queryFn: () => api.getNodeCheck(projectId, scope),
    staleTime: 15_000,
  });
  const mechanics: NodeCheckMechanic[] = useMemo(() => checkQ.data?.mechanics ?? [], [checkQ.data]);
  const customItems = useMemo(() => mechanics.filter((item) => item.custom), [mechanics]);

  const saveSettings = useMutation({
    mutationFn: (patch: Record<string, unknown>) => api.saveNodeCheckSettings(projectId, scope, patch),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["node-check", projectId, scope] });
      void queryClient.invalidateQueries({ queryKey: ["node-check-settings", projectId, scope] });
      void queryClient.invalidateQueries({ queryKey: ["node-check-prompt", projectId, scope] });
    },
    onError: (error) => toast.error(errorMessageFromUnknown(error)),
  });

  const customPayload = (items: NodeCheckMechanic[]): NodeCheckCustomMechanic[] =>
    items.map((item) => ({
      id: item.id,
      title: item.title,
      rule: item.rule,
      threshold: item.threshold ?? 80,
    }));

  const setThreshold = (item: NodeCheckMechanic, threshold: number) => {
    saveSettings.mutate({ thresholds: { [item.id]: threshold } });
  };
  const setEnabled = (item: NodeCheckMechanic, enabled: boolean) => {
    saveSettings.mutate({ mechanics: { [item.id]: enabled } });
  };

  const saveRule = (item: NodeCheckMechanic, text: string) => {
    if (item.custom) {
      const next = customPayload(customItems).map((entry) =>
        entry.id === item.id ? { ...entry, rule: text } : entry,
      );
      saveSettings.mutate({ custom_mechanics: next }, { onSuccess: () => toast.success(t("Текст правила сохранён")) });
      return;
    }
    saveSettings.mutate(
      { rule_texts: { [item.id]: text } },
      { onSuccess: () => toast.success(t("Текст правила сохранён")) },
    );
  };

  const resetRule = (item: NodeCheckMechanic) => {
    if (item.custom) return;
    saveSettings.mutate(
      { rule_texts: { [item.id]: item.hint } },
      {
        onSuccess: () => {
          setDraft(item.hint);
          toast.success(t("Вернул исходный текст"));
        },
      },
    );
  };

  const addRule = () => {
    const title = newTitle.trim();
    const rule = newRule.trim();
    if (!title || !rule) {
      toast.error(t("Нужны название и текст правила"));
      return;
    }
    const next: NodeCheckCustomMechanic[] = [
      ...customPayload(customItems),
      { title, rule, threshold: newThreshold },
    ];
    saveSettings.mutate(
      { custom_mechanics: next },
      {
        onSuccess: () => {
          toast.success(t("Правило добавлено — оно уже в промте проверки"));
          setNewTitle("");
          setNewRule("");
          setNewThreshold(80);
          setAdding(false);
        },
      },
    );
  };

  const removeRule = (item: NodeCheckMechanic) => {
    const next = customPayload(customItems).filter((entry) => entry.id !== item.id);
    saveSettings.mutate({ custom_mechanics: next }, { onSuccess: () => toast.success(t("Правило удалено")) });
  };

  if (checkQ.isLoading) {
    return (
      <p className="flex items-center gap-1 text-[11px] text-muted-foreground">
        <Loader2 className="h-3 w-3 animate-spin" /> {t("загружаю правила")}
      </p>
    );
  }
  if (checkQ.isError) {
    return <p className="text-[11px] text-red-300">{errorMessageFromUnknown(checkQ.error)}</p>;
  }

  const groups: { title: string; items: NodeCheckMechanic[] }[] = [];
  for (const item of mechanics) {
    const title = item.custom ? "Свои правила" : item.group_title || "Правила проверки";
    const bucket = groups.find((group) => group.title === title);
    if (bucket) bucket.items.push(item);
    else groups.push({ title, items: [item] });
  }

  return (
    <div className="flex flex-col gap-1.5">
      <p className="text-[10px] text-muted-foreground">{t("Если оценка включённой механики ниже порога, будет перегенерация до лимита циклов (в режиме «с перегенерацией»). Порог по умолчанию — 80/100.")}</p>
      {groups.map((group) => (
        <div key={group.title} className="flex flex-col gap-1">
          <p className="text-[10px] uppercase tracking-wide text-muted-foreground">{t(group.title)}</p>
          {group.items.map((item) => {
            const open = ruleOpen === item.id;
            return (
              <div
                key={item.id}
                className={cn("rounded-lg border border-white/15 bg-white/[0.03] px-1.5 py-1", !item.enabled && "opacity-60")}
              >
                <div className="flex items-start gap-1.5">
                  <button
                    type="button"
                    aria-expanded={open}
                    title={t("Показать и поправить реальный текст правила")}
                    className="flex min-w-0 flex-1 items-start gap-1 text-left text-[11px] font-medium leading-snug hover:text-white"
                    onClick={() => {
                      setRuleOpen(open ? null : item.id);
                      setDraft(open ? "" : item.rule);
                    }}
                  >
                    {open ? (
                      <ChevronDown className="mt-0.5 h-3 w-3 shrink-0 text-white/45" />
                    ) : (
                      <ChevronRight className="mt-0.5 h-3 w-3 shrink-0 text-white/45" />
                    )}
                    <span className="min-w-0">
                      {item.title}
                      {item.edited ? <span className="ml-1 text-[9px] text-amber-300">{t("правлено")}</span> : null}
                    </span>
                  </button>
                  <label className="flex shrink-0 items-center gap-1 text-[10px]">
                    <input type="checkbox" checked={item.enabled} disabled={saveSettings.isPending}
                      aria-label={t("Включить правило «{title}»", { title: item.title })}
                      onChange={(event) => setEnabled(item, event.target.checked)} />
                    {t("вкл.")}
                  </label>
                  <ThresholdInput key={`${item.id}:${item.threshold ?? 80}`} value={item.threshold ?? 80}
                    label={t("Порог «{title}»", { title: item.title })} disabled={saveSettings.isPending}
                    onSave={(value) => setThreshold(item, value)} />
                  {item.custom ? (
                    <button
                      type="button"
                      aria-label={t("Удалить правило «{title}»", { title: item.title })}
                      title={t("Удалить своё правило")}
                      className="shrink-0 text-white/35 hover:text-red-300"
                      disabled={saveSettings.isPending}
                      onClick={() => removeRule(item)}
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  ) : null}
                </div>

                {open ? (
                  <div className="mt-1 flex flex-col gap-1">
                    <textarea
                      value={draft}
                      onChange={(event) => setDraft(event.target.value)}
                      aria-label={t("Текст правила «{title}»", { title: item.title })}
                      className="h-28 w-full resize-none rounded border border-amber-400/40 bg-black/50 p-1.5 text-[10px] leading-snug text-white/90 outline-none"
                    />
                    <div className="flex items-center justify-end gap-1.5">
                      <button
                        type="button"
                        className="flex h-5 items-center gap-1 rounded border border-emerald-400/40 bg-emerald-500/15 px-1.5 text-[10px] text-emerald-100 hover:bg-emerald-500/25 disabled:opacity-50"
                        disabled={saveSettings.isPending || !draft.trim()}
                        onClick={() => saveRule(item, draft.trim())}
                      >
                        {t("Сохранить текст")}
                      </button>
                      {item.custom || item.edited ? (
                        <button
                          type="button"
                          title={item.custom ? t("Закрыть") : t("Вернуть исходный текст")}
                          className="flex h-5 items-center gap-1 rounded border border-border px-1.5 text-[10px] hover:bg-white/5"
                          disabled={saveSettings.isPending}
                          onClick={() => (item.custom ? setRuleOpen(null) : resetRule(item))}
                        >
                          <RotateCcw className="h-2.5 w-2.5" />
                          {item.custom ? t("закрыть") : t("сброс")}
                        </button>
                      ) : null}
                    </div>
                  </div>
                ) : (
                  <p className="mt-0.5 line-clamp-2 pl-4 text-[10px] leading-snug text-muted-foreground">{item.rule}</p>
                )}
              </div>
            );
          })}
        </div>
      ))}

      {adding ? (
        <div className="rounded-lg border border-amber-400/40 bg-amber-500/[0.06] p-1.5">
          <input
            value={newTitle}
            onChange={(event) => setNewTitle(event.target.value)}
            placeholder={t("Название правила, например «Свет»")}
            aria-label={t("Название своего правила")}
            className="mb-1 h-6 w-full rounded border border-white/20 bg-black/50 px-1.5 text-[11px] text-white outline-none placeholder:text-white/35"
          />
          <textarea
            value={newRule}
            onChange={(event) => setNewRule(event.target.value)}
            placeholder={t("Что проверять: текст правила, он уйдёт в промт как есть")}
            aria-label={t("Текст своего правила")}
            className="h-20 w-full resize-none rounded border border-white/20 bg-black/50 p-1.5 text-[10px] leading-snug text-white outline-none placeholder:text-white/35"
          />
          <div className="mt-1 flex items-center gap-1">
            <label className="flex items-center gap-1 text-[10px]">{t("Порог")}
              <ThresholdInput key={newThreshold} value={newThreshold} label={t("Порог нового правила")} onSave={setNewThreshold} />
            </label>
            <button
              type="button"
              className="ml-auto h-6 rounded border border-emerald-400/40 bg-emerald-500/15 px-2 text-[10px] text-emerald-100 hover:bg-emerald-500/25 disabled:opacity-50"
              disabled={saveSettings.isPending}
              onClick={addRule}
            >
              {t("Добавить")}
            </button>
            <button
              type="button"
              className="h-6 rounded border border-border px-2 text-[10px] hover:bg-white/5"
              onClick={() => {
                setAdding(false);
                setNewTitle("");
                setNewRule("");
              }}
            >
              {t("Отмена")}
            </button>
          </div>
        </div>
      ) : (
        <button
          type="button"
          className="flex h-6 items-center justify-center gap-1 rounded border border-dashed border-white/25 text-[10px] text-white/60 hover:border-white/40 hover:text-white"
          onClick={() => setAdding(true)}
        >
          <Plus className="h-3 w-3" />
          {t("Добавить своё правило")}
        </button>
      )}
    </div>
  );
}

export function CheckRulesEditor({ projectId, scope }: { projectId: number; scope: NodeCheckScope }) {
  const t = useT("studio");
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);

  const rulesQ = useQuery<NodeCheckPromptResponse>({
    queryKey: ["node-check-prompt", projectId, scope],
    queryFn: () => api.getNodeCheckPrompt(projectId, scope),
    staleTime: 60_000,
  });
  const saveRules = useMutation({
    mutationFn: (text: string) => api.saveNodeCheckPrompt(projectId, scope, { text }),
    onSuccess: () => {
      toast.success(t("Правила проверки сохранены"));
      setEditing(false);
      void queryClient.invalidateQueries({ queryKey: ["node-check-prompt", projectId, scope] });
    },
    onError: (error) => toast.error(errorMessageFromUnknown(error)),
  });

  if (rulesQ.isLoading) {
    return (
      <p className="flex items-center gap-1 text-[11px] text-muted-foreground">
        <Loader2 className="h-3 w-3 animate-spin" /> {t("загружаю правила")}
      </p>
    );
  }
  if (rulesQ.isError) {
    return <p className="text-[11px] text-red-300">{errorMessageFromUnknown(rulesQ.error)}</p>;
  }

  const template = rulesQ.data?.template ?? rulesQ.data?.text ?? "";
  const text = draft ?? (editing ? template : rulesQ.data?.text ?? "");
  return (
    <>
      <textarea
        value={text}
        readOnly={!editing}
        onChange={(event) => setDraft(event.target.value)}
        aria-label={t("Правила проверки")}
        className={cn(
          "h-48 w-full resize-none rounded border bg-black/40 p-1.5 font-mono text-[10px] leading-snug outline-none",
          editing ? "border-amber-400/50 text-white/90" : "border-border text-white/60",
        )}
      />
      <p className="mt-1 text-[9px] leading-snug text-white/40">
        {t("Сейчас показан готовый промт с подставленными правилами. При правке открывается шаблон: место вставки правил —")} {"{{MECHANICS}}"}.
      </p>
      <div className="mt-1 flex items-center justify-end gap-1.5">
        {editing ? (
          <>
            <button
              type="button"
              className="h-6 rounded border border-emerald-400/40 bg-emerald-500/15 px-2 text-[10px] text-emerald-100 hover:bg-emerald-500/25 disabled:opacity-50"
              disabled={saveRules.isPending}
              onClick={() => saveRules.mutate(text)}
            >
              {saveRules.isPending ? t("Сохраняю…") : t("Сохранить правила")}
            </button>
            <button
              type="button"
              className="h-6 rounded border border-border px-2 text-[10px] hover:bg-white/5"
              onClick={() => {
                setEditing(false);
                setDraft(null);
              }}
            >
              {t("Отмена")}
            </button>
          </>
        ) : (
          <button
            type="button"
            className="flex h-6 items-center gap-1 rounded border border-border px-2 text-[10px] hover:bg-white/5"
            onClick={() => {
              setDraft(template);
              setEditing(true);
            }}
          >
            <Pencil className="h-3 w-3" />
            {t("Править правила")}
          </button>
        )}
      </div>
    </>
  );
}
