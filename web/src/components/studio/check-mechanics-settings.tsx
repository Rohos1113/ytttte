"use client";

/**
 * Механики проверки: каждая привязана к своему куску промта.
 *
 * Клик по названию — реальный текст правила (его можно поправить), три реакции
 * на ошибку: красное «критич», жёлтое «внимание», белое «игнор». Выключенная или
 * игнорируемая механика целиком исчезает из промта. Свои правила добавляются тут же.
 */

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
  NodeCheckSeverity,
} from "@/lib/types";
import { errorMessageFromUnknown } from "@/lib/error-message";
import { cn } from "@/lib/utils";

const SEVERITIES: { id: NodeCheckSeverity; label: string; title: string; className: string; active: string }[] = [
  {
    id: "critical",
    label: "критич",
    title: "Критическая ошибка — картинка провальная (красное)",
    className: "border-red-500/30 text-red-300/80 hover:bg-red-500/10",
    active: "border-red-400/70 bg-red-500/25 text-red-100",
  },
  {
    id: "attention",
    label: "внимание",
    title: "Требует внимания — замечание в списке, но не провал (жёлтое)",
    className: "border-amber-500/30 text-amber-300/80 hover:bg-amber-500/10",
    active: "border-amber-400/70 bg-amber-500/25 text-amber-100",
  },
  {
    id: "ignore",
    label: "игнор",
    title: "Игнорировать — правила нет в промте совсем (белое)",
    className: "border-white/20 text-white/50 hover:bg-white/10",
    active: "border-white/60 bg-white/20 text-white",
  },
];

function severityOf(item: NodeCheckMechanic): NodeCheckSeverity {
  return item.severity;
}

export function MechanicsSettings({ projectId, scope }: { projectId: number; scope: NodeCheckScope }) {
  const queryClient = useQueryClient();
  const [ruleOpen, setRuleOpen] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [adding, setAdding] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const [newRule, setNewRule] = useState("");
  const [newSeverity, setNewSeverity] = useState<NodeCheckSeverity>("critical");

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
    },
    onError: (error) => toast.error(errorMessageFromUnknown(error)),
  });

  const customPayload = (items: NodeCheckMechanic[]): NodeCheckCustomMechanic[] =>
    items.map((item) => ({
      id: item.id,
      title: item.title,
      rule: item.rule,
      severity: severityOf(item),
    }));

  const setSeverity = (item: NodeCheckMechanic, severity: NodeCheckSeverity) => {
    const next: Record<string, NodeCheckSeverity> = {};
    for (const mech of mechanics) next[mech.id] = mech.id === item.id ? severity : mech.severity;
    saveSettings.mutate({ severity: next });
  };

  const saveRule = (item: NodeCheckMechanic, text: string) => {
    if (item.custom) {
      const next = customPayload(customItems).map((entry) =>
        entry.id === item.id ? { ...entry, rule: text } : entry,
      );
      saveSettings.mutate({ custom_mechanics: next }, { onSuccess: () => toast.success("Текст правила сохранён") });
      return;
    }
    saveSettings.mutate(
      { rule_texts: { [item.id]: text } },
      { onSuccess: () => toast.success("Текст правила сохранён") },
    );
  };

  const resetRule = (item: NodeCheckMechanic) => {
    if (item.custom) return;
    saveSettings.mutate(
      { rule_texts: { [item.id]: item.hint } },
      {
        onSuccess: () => {
          setDraft(item.hint);
          toast.success("Вернул исходный текст");
        },
      },
    );
  };

  const addRule = () => {
    const title = newTitle.trim();
    const rule = newRule.trim();
    if (!title || !rule) {
      toast.error("Нужны название и текст правила");
      return;
    }
    const next: NodeCheckCustomMechanic[] = [
      ...customPayload(customItems),
      { title, rule, severity: newSeverity },
    ];
    saveSettings.mutate(
      { custom_mechanics: next },
      {
        onSuccess: () => {
          toast.success("Правило добавлено — оно уже в промте проверки");
          setNewTitle("");
          setNewRule("");
          setNewSeverity("critical");
          setAdding(false);
        },
      },
    );
  };

  const removeRule = (item: NodeCheckMechanic) => {
    const next = customPayload(customItems).filter((entry) => entry.id !== item.id);
    saveSettings.mutate({ custom_mechanics: next }, { onSuccess: () => toast.success("Правило удалено") });
  };

  if (checkQ.isLoading) {
    return (
      <p className="flex items-center gap-1 text-[11px] text-muted-foreground">
        <Loader2 className="h-3 w-3 animate-spin" /> загружаю правила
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
      {groups.map((group) => (
        <div key={group.title} className="flex flex-col gap-1">
          <p className="text-[10px] uppercase tracking-wide text-muted-foreground">{group.title}</p>
          {group.items.map((item) => {
            const open = ruleOpen === item.id;
            return (
              <div
                key={item.id}
                className={cn(
                  "rounded-lg border px-1.5 py-1",
                  item.severity === "critical"
                    ? "border-red-500/25 bg-red-500/[0.06]"
                    : item.severity === "attention"
                      ? "border-amber-500/25 bg-amber-500/[0.06]"
                      : "border-white/15 bg-white/[0.03]",
                )}
              >
                <div className="flex items-start gap-1.5">
                  <button
                    type="button"
                    aria-expanded={open}
                    title="Показать и поправить реальный текст правила"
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
                      {item.edited ? <span className="ml-1 text-[9px] text-amber-300">правлено</span> : null}
                    </span>
                  </button>
                  <div role="group" aria-label={`Реакция на ошибку «${item.title}»`} className="flex shrink-0 gap-0.5">
                    {SEVERITIES.map((level) => (
                      <button
                        key={level.id}
                        type="button"
                        aria-pressed={item.severity === level.id}
                        aria-label={`${item.title}: ${level.title}`}
                        title={level.title}
                        disabled={saveSettings.isPending}
                        onClick={() => setSeverity(item, level.id)}
                        className={cn(
                          "h-5 rounded border px-1 text-[9px] leading-none transition-colors disabled:opacity-50",
                          item.severity === level.id ? level.active : level.className,
                        )}
                      >
                        {level.label}
                      </button>
                    ))}
                  </div>
                  {item.custom ? (
                    <button
                      type="button"
                      aria-label={`Удалить правило «${item.title}»`}
                      title="Удалить своё правило"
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
                      aria-label={`Текст правила «${item.title}»`}
                      className="h-28 w-full resize-none rounded border border-amber-400/40 bg-black/50 p-1.5 text-[10px] leading-snug text-white/90 outline-none"
                    />
                    <div className="flex items-center justify-end gap-1.5">
                      <button
                        type="button"
                        className="flex h-5 items-center gap-1 rounded border border-emerald-400/40 bg-emerald-500/15 px-1.5 text-[10px] text-emerald-100 hover:bg-emerald-500/25 disabled:opacity-50"
                        disabled={saveSettings.isPending || !draft.trim()}
                        onClick={() => saveRule(item, draft.trim())}
                      >
                        Сохранить текст
                      </button>
                      {item.custom || item.edited ? (
                        <button
                          type="button"
                          title={item.custom ? "Закрыть" : "Вернуть исходный текст"}
                          className="flex h-5 items-center gap-1 rounded border border-border px-1.5 text-[10px] hover:bg-white/5"
                          disabled={saveSettings.isPending}
                          onClick={() => (item.custom ? setRuleOpen(null) : resetRule(item))}
                        >
                          <RotateCcw className="h-2.5 w-2.5" />
                          {item.custom ? "закрыть" : "сброс"}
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
            placeholder="Название правила, например «Свет»"
            aria-label="Название своего правила"
            className="mb-1 h-6 w-full rounded border border-white/20 bg-black/50 px-1.5 text-[11px] text-white outline-none placeholder:text-white/35"
          />
          <textarea
            value={newRule}
            onChange={(event) => setNewRule(event.target.value)}
            placeholder="Что проверять: текст правила, он уйдёт в промт как есть"
            aria-label="Текст своего правила"
            className="h-20 w-full resize-none rounded border border-white/20 bg-black/50 p-1.5 text-[10px] leading-snug text-white outline-none placeholder:text-white/35"
          />
          <div className="mt-1 flex items-center gap-1">
            <div role="group" aria-label="Реакция на ошибку для нового правила" className="flex gap-0.5">
              {SEVERITIES.map((level) => (
                <button
                  key={level.id}
                  type="button"
                  aria-pressed={newSeverity === level.id}
                  title={level.title}
                  onClick={() => setNewSeverity(level.id)}
                  className={cn(
                    "h-5 rounded border px-1 text-[9px] leading-none",
                    newSeverity === level.id ? level.active : level.className,
                  )}
                >
                  {level.label}
                </button>
              ))}
            </div>
            <button
              type="button"
              className="ml-auto h-6 rounded border border-emerald-400/40 bg-emerald-500/15 px-2 text-[10px] text-emerald-100 hover:bg-emerald-500/25 disabled:opacity-50"
              disabled={saveSettings.isPending}
              onClick={addRule}
            >
              Добавить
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
              Отмена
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
          Добавить своё правило
        </button>
      )}
    </div>
  );
}

export function CheckRulesEditor({ projectId, scope }: { projectId: number; scope: NodeCheckScope }) {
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
      toast.success("Правила проверки сохранены");
      setEditing(false);
      void queryClient.invalidateQueries({ queryKey: ["node-check-prompt", projectId, scope] });
    },
    onError: (error) => toast.error(errorMessageFromUnknown(error)),
  });

  if (rulesQ.isLoading) {
    return (
      <p className="flex items-center gap-1 text-[11px] text-muted-foreground">
        <Loader2 className="h-3 w-3 animate-spin" /> загружаю правила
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
        aria-label="Правила проверки"
        className={cn(
          "h-48 w-full resize-none rounded border bg-black/40 p-1.5 font-mono text-[10px] leading-snug outline-none",
          editing ? "border-amber-400/50 text-white/90" : "border-border text-white/60",
        )}
      />
      <p className="mt-1 text-[9px] leading-snug text-white/40">
        Сейчас показан готовый промт с подставленными правилами. При правке открывается шаблон: место
        вставки правил — {"{{MECHANICS}}"}.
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
              {saveRules.isPending ? "Сохраняю…" : "Сохранить правила"}
            </button>
            <button
              type="button"
              className="h-6 rounded border border-border px-2 text-[10px] hover:bg-white/5"
              onClick={() => {
                setEditing(false);
                setDraft(null);
              }}
            >
              Отмена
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
            Править правила
          </button>
        )}
      </div>
    </>
  );
}
