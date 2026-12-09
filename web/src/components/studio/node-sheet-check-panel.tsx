"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Copy,
  Download,
  History,
  Loader2,
  RefreshCw,
  ShieldCheck,
  X,
} from "lucide-react";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { CheckRulesEditor, MechanicsSettings } from "@/components/studio/check-mechanics-settings";
import { api } from "@/lib/api";
import { errorMessageFromUnknown } from "@/lib/error-message";
import { cn } from "@/lib/utils";
import type {
  NodeCheckHistoryItem,
  NodeCheckHistoryResponse,
  NodeCheckResponse,
  NodeCheckScope,
  NodeCheckSettings,
  NodeCheckSettingsResponse,
  NodeCheckUnit,
} from "@/lib/types";

const SCOPE_LABELS: Record<NodeCheckScope, string> = {
  heroes: "Персонажи",
  locations: "Локации",
  backgrounds: "Фоны",
  frames: "Картинки",
};

const JOB_LABELS: Record<NodeCheckResponse["job"]["status"], string> = {
  idle: "не запускалась",
  running: "идёт",
  done: "готово",
  error: "ошибка",
  cancelled: "остановлена",
};

/** Режим запуска: вручную кнопкой или на каждое поступившее изображение. */
const RUN_MODE_CHOICES: Array<{ id: "manual" | "auto"; label: string; hint: string }> = [
  {
    id: "manual",
    label: "по кнопке",
    hint: "Проверка запускается вручную: «Проверить всё» или «Проверить выбранные»",
  },
  {
    id: "auto",
    label: "авто",
    hint: "Проверять автоматически каждое поступившее изображение — без нажатия кнопки",
  },
];

/** Вариант проверки: только вердикты или вердикты + перегенерация с перепроверкой. */
const CHECK_MODE_CHOICES: Array<{
  id: "notify" | "auto";
  label: string;
  hint: string;
}> = [
  {
    id: "notify",
    label: "только проверка",
    hint: "Показываем вердикты и ошибки — картинки не меняются",
  },
  {
    id: "auto",
    label: "с перегенерацией",
    hint: "Плохие карточки перерисовываются и проверяются снова, в пределах числа циклов",
  },
];

const MIN_CYCLES = 1;
const MAX_CYCLES = 5;
const DEFAULT_CYCLES = 2;
/** Сколько ждём обновлённый вердикт после «перегенерировать», мс. */
const APPLY_WATCH_MS = 180_000;

function clampCycles(value: number): number {
  if (!Number.isFinite(value)) return DEFAULT_CYCLES;
  return Math.min(MAX_CYCLES, Math.max(MIN_CYCLES, Math.round(value)));
}

function verdictLabel(verdict: NodeCheckUnit["verdict"]): string {
  if (verdict === "pass") return "pass";
  if (verdict === "fail") return "fail";
  return "не проверено";
}

function verdictChipClass(verdict: NodeCheckUnit["verdict"]): string {
  if (verdict === "pass") return "border-emerald-400/40 bg-emerald-500/15 text-emerald-300";
  if (verdict === "fail") return "border-red-400/40 bg-red-500/15 text-red-300";
  return "border-white/15 bg-white/5 text-white/60";
}

function rowBorderClass(verdict: NodeCheckUnit["verdict"]): string {
  if (verdict === "fail") return "border-red-400/30";
  if (verdict === "pass") return "border-emerald-400/25";
  return "border-border";
}

function thumbOf(unit: NodeCheckUnit): string | null {
  return unit.image_url ?? unit.images?.find((image) => image.url)?.url ?? null;
}

function shortDate(iso?: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatSize(bytes?: number | null): string {
  if (bytes == null || bytes <= 0) return "—";
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} МБ`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} КБ`;
  return `${bytes} Б`;
}

/** Дата референса или пометка «архив» (у архивных created_at пустой). */
function historyWhen(item: NodeCheckHistoryItem): string {
  const date = shortDate(item.created_at);
  if (date) return date;
  return item.archived ? "архив" : "дата неизвестна";
}

function refsWord(count: number): string {
  const mod10 = count % 10;
  const mod100 = count % 100;
  if (mod10 === 1 && mod100 !== 11) return "референс";
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return "референса";
  return "референсов";
}

/**
 * Radix после портальных операций оставляет body { pointer-events: none } —
 * та же страховка, что в montage-image-check-menu.
 */
function restoreDocumentPointerEvents() {
  if (typeof document === "undefined") return;
  document.body.style.removeProperty("pointer-events");
  document.documentElement.style.removeProperty("pointer-events");
}

/**
 * Проверка карточек ноды (локации / персонажи / фоны).
 *
 * В шапке — кнопка «Проверка» с бейджем и компактный переключатель режима
 * запуска (по кнопке / авто на каждое изображение). В диалоге: вариант проверки
 * (только вердикты / с перегенерацией + число циклов), выбор конкретных карточек
 * чекбоксами, аккордеоны с ошибками, промтом и историей циклов, и кнопка
 * «перегенерировать» справа от каждой карточки. Механика общая для трёх нод,
 * различается только scope. «Картинки» монтажа проверяются отдельно
 * (montage-image-check-menu).
 */
export function NodeSheetCheckPanel({
  projectId,
  scope,
  title,
  compact = false,
}: {
  projectId: number;
  scope: NodeCheckScope;
  title?: string;
  /** Компактный вид для шапки ноды на канвасе: только «Проверка» + «История». */
  compact?: boolean;
}) {
  const queryClient = useQueryClient();
  const label = title ?? SCOPE_LABELS[scope];

  const [dialogOpen, setDialogOpen] = useState(false);
  /** Галерея истории референсов (все версии картинок ноды). */
  const [historyOpen, setHistoryOpen] = useState(false);
  /** Раскрытые строки аккордеона: key -> открыта. */
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  /** Какие карточки отмечены для проверки. */
  const [selected, setSelected] = useState<string[]>([]);
  /** Карточки, по которым запущена перегенерация: ждём новый вердикт в polling. */
  const [watch, setWatch] = useState<Record<string, { since: number; baseline: string | null }>>({});
  /** Черновик числа циклов: вводится вручную, сохраняется на blur/Enter. */
  const [cyclesDraft, setCyclesDraft] = useState(String(DEFAULT_CYCLES));
  const prevStatusRef = useRef<string | null>(null);
  const watchTimers = useRef<Record<string, ReturnType<typeof setTimeout>>>({});

  const watching = Object.keys(watch).length > 0;

  const checkQ = useQuery<NodeCheckResponse>({
    queryKey: ["node-check", projectId, scope],
    queryFn: () => api.getNodeCheck(projectId, scope),
    enabled: Number.isFinite(projectId),
    staleTime: 0,
    refetchInterval: (query) => {
      const status = query.state.data?.job?.status;
      return status === "running" || watching ? 2500 : false;
    },
  });

  /**
   * Настройки отдельным запросом: основной GET может их не отдавать.
   * 404 у старого бэкенда не должен ломать панель — молча живём на дефолтах.
   */
  const settingsQ = useQuery<NodeCheckSettingsResponse>({
    queryKey: ["node-check-settings", projectId, scope],
    queryFn: () => api.getNodeCheckSettings(projectId, scope),
    enabled: Number.isFinite(projectId),
    staleTime: 30_000,
    retry: false,
  });

  const data = checkQ.data;
  const units = useMemo(() => data?.units ?? [], [data?.units]);
  const job = data?.job;
  const running = job?.status === "running";

  const settings: NodeCheckSettings = {
    ...(data?.settings ?? {}),
    ...(settingsQ.data?.settings ?? {}),
  };
  const mode: "notify" | "auto" = settings.mode === "auto" ? "auto" : "notify";
  const autoCheck = settings.auto_check === true;
  const maxCycles = clampCycles(settings.max_cycles ?? DEFAULT_CYCLES);

  // Приехали новые настройки — подтягиваем черновик числа циклов.
  useEffect(() => {
    setCyclesDraft(String(maxCycles));
  }, [maxCycles]);

  const passCount = units.filter((unit) => unit.verdict === "pass").length;
  const failCount = units.filter((unit) => unit.verdict === "fail").length;
  const uncheckedCount = units.filter((unit) => unit.verdict == null).length;

  const selectedSet = useMemo(() => new Set(selected), [selected]);
  const validSelected = useMemo(
    () => units.filter((unit) => selectedSet.has(unit.key)).map((unit) => unit.key),
    [units, selectedSet],
  );
  const allSelected = units.length > 0 && validSelected.length === units.length;

  // Все карточки по умолчанию СВЁРНУТЫ: ошибки и промт открывает сам человек,
  // а не панель. Раньше провалы раскрывались автоматически — владелец просил убрать.

  // Готовый прогон: показываем итог один раз, на переходе running -> done/error.
  useEffect(() => {
    const status = data?.job?.status ?? null;
    const prev = prevStatusRef.current;
    prevStatusRef.current = status;
    if (!status || status === prev) return;
    if (prev !== "running") return;
    if (status === "done") {
      const fails = (data?.units ?? []).filter((unit) => unit.verdict === "fail").length;
      if (fails > 0) toast.message(`Проверка «${label}»: проблем ${fails}`);
      else toast.success(`Проверка «${label}»: всё ок`);
    } else if (status === "error") {
      toast.error(data?.job?.error || `Проверка «${label}» не удалась`);
    }
  }, [data, label]);

  // Polling после «перегенерировать»: как только у карточки обновился вердикт — хватит.
  useEffect(() => {
    if (!data) return;
    setWatch((current) => {
      const keys = Object.keys(current);
      if (keys.length === 0) return current;
      const next = { ...current };
      let changed = false;
      for (const key of keys) {
        const unit = data.units.find((candidate) => candidate.key === key);
        const refreshed = unit?.checked_at != null && unit.checked_at !== current[key].baseline;
        if (refreshed || Date.now() - current[key].since > APPLY_WATCH_MS) {
          delete next[key];
          changed = true;
        }
      }
      return changed ? next : current;
    });
  }, [data]);

  // Таймеры ожидания не должны переживать компонент.
  useEffect(() => {
    const timers = watchTimers.current;
    return () => {
      for (const timer of Object.values(timers)) clearTimeout(timer);
    };
  }, []);

  const saveMut = useMutation({
    mutationFn: (patch: Partial<NodeCheckSettings>) =>
      api.saveNodeCheckSettings(projectId, scope, patch),
    onSuccess: (res, patch) => {
      const next: NodeCheckSettings = { ...(res?.settings ?? patch) };
      queryClient.setQueryData<NodeCheckResponse>(
        ["node-check", projectId, scope],
        (old) => (old ? { ...old, settings: { ...(old.settings ?? {}), ...next } } : old),
      );
      queryClient.setQueryData<NodeCheckSettingsResponse>(
        ["node-check-settings", projectId, scope],
        { settings: next },
      );
    },
    onError: (e) => {
      toast.error(errorMessageFromUnknown(e));
      void settingsQ.refetch();
    },
  });

  const runMut = useMutation({
    mutationFn: (opts: { unitKeys: string[] | null }) =>
      api.runNodeCheck(projectId, scope, opts.unitKeys, mode === "notify"),
    onSuccess: (res, opts) => {
      if (res.already_running) {
        toast.message("Проверка уже выполняется");
        void checkQ.refetch();
        return;
      }
      const count = opts.unitKeys?.length ?? 0;
      toast.message(
        count > 0
          ? `Проверка ${count} карточек «${label}» запущена`
          : `Проверка «${label}» запущена`,
      );
      if (count > 0) setSelected([]);
      void checkQ.refetch();
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const cancelMut = useMutation({
    mutationFn: () => api.cancelNodeCheck(projectId, scope),
    onSuccess: (res) => {
      toast.message(
        res.cancelled ? "Останавливаем проверку…" : "Проверка уже не выполняется",
      );
      void checkQ.refetch();
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const applyMut = useMutation({
    mutationFn: (unit: NodeCheckUnit) =>
      api.applyNodeCheckRegen(projectId, scope, {
        unit_key: unit.key,
        regen_prompt: unit.regen_prompt ?? "",
      }),
    onSuccess: (res, unit) => {
      toast.message(
        res.started
          ? `Перегенерация «${unit.title}» запущена — ждём новый вердикт`
          : "Перегенерация уже выполняется",
      );
      setWatch((current) => ({
        ...current,
        [unit.key]: { since: Date.now(), baseline: unit.checked_at },
      }));
      if (watchTimers.current[unit.key]) clearTimeout(watchTimers.current[unit.key]);
      watchTimers.current[unit.key] = setTimeout(() => {
        setWatch((current) => {
          if (!(unit.key in current)) return current;
          const next = { ...current };
          delete next[unit.key];
          return next;
        });
        delete watchTimers.current[unit.key];
      }, APPLY_WATCH_MS);
      void checkQ.refetch();
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
    onSettled: () => {
      queueMicrotask(restoreDocumentPointerEvents);
    },
  });

  const copyPrompt = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast.success("Промт скопирован в буфер обмена");
    } catch {
      toast.error("Не удалось скопировать промт");
    }
  };

  const commitCycles = () => {
    const parsed = Number.parseInt(cyclesDraft, 10);
    const next = clampCycles(Number.isFinite(parsed) ? parsed : maxCycles);
    setCyclesDraft(String(next));
    if (next !== maxCycles) saveMut.mutate({ max_cycles: next });
  };

  const toggleSelected = (key: string) => {
    setSelected((current) =>
      current.includes(key) ? current.filter((item) => item !== key) : [...current, key],
    );
  };

  const toggleAllSelected = () => {
    setSelected(allSelected ? [] : units.map((unit) => unit.key));
  };

  /** Из галереи истории — к карточке в панели проверки с раскрытым аккордеоном. */
  const jumpToUnit = (unitKey: string) => {
    setHistoryOpen(false);
    setExpanded((current) => ({ ...current, [unitKey]: true }));
    // Даём галерее закрыться, иначе два модальных диалога Radix спорят за фокус.
    window.setTimeout(() => {
      setDialogOpen(true);
      void checkQ.refetch();
      window.setTimeout(() => {
        document
          .getElementById(`node-check-unit-${unitKey}`)
          ?.scrollIntoView({ block: "center", behavior: "smooth" });
      }, 200);
    }, 140);
  };

  const badgeClass =
    failCount > 0
      ? "border-red-400/40 bg-red-500/15 text-red-300"
      : passCount > 0
        ? "border-emerald-400/40 bg-emerald-500/15 text-emerald-300"
        : "border-white/15 bg-white/5 text-white/60";
  const badgeText =
    failCount > 0 ? `fail ${failCount}` : passCount > 0 ? `pass ${passCount}` : "—";
  const badgeTitle = running
    ? `Проверка «${label}» идёт: ${job?.units_done ?? 0}/${job?.units_total ?? units.length}`
    : `Проверка «${label}»: pass ${passCount}, fail ${failCount}, без вердикта ${uncheckedCount}`;

  const hasChecked = Boolean(data?.checked_at) || units.some((unit) => unit.verdict != null);
  const total = job?.units_total ?? units.length;
  const done = job?.units_done ?? 0;
  const progressPct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
  const cycle = job?.cycle ?? null;
  const cycleOf = job?.cycle_of ?? null;
  const progressLabel = `${cycle != null ? `цикл ${cycle}${cycleOf != null ? `/${cycleOf}` : ""}, ` : ""}проверено ${done}/${total}`;

  return (
    <>
      {/* Шапка ноды: кнопка «Проверка» + режим запуска */}
      <div className="flex items-center gap-1">
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="h-7 gap-1.5 px-2 text-[11px]"
          title={badgeTitle}
          aria-label={`Проверка: ${label}`}
          onClick={() => {
            setDialogOpen(true);
            void checkQ.refetch();
            void settingsQ.refetch();
          }}
        >
          {running ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <ShieldCheck className="h-3.5 w-3.5" />
          )}
          Проверка
          <span
            className={cn(
              "rounded-full border px-1.5 py-0 text-[10px] font-medium leading-4",
              badgeClass,
            )}
          >
            {badgeText}
          </span>
        </Button>

        {compact ? null : (
          <div
            role="group"
            aria-label="Режим запуска проверки"
            className="flex items-center overflow-hidden rounded-md border border-white/15"
          >
            {RUN_MODE_CHOICES.map((choice) => {
              const active = choice.id === "auto" ? autoCheck : !autoCheck;
              return (
                <button
                  key={choice.id}
                  type="button"
                  aria-pressed={active}
                  disabled={saveMut.isPending}
                  title={choice.hint}
                  onClick={() => {
                    if (active) return;
                    saveMut.mutate({ auto_check: choice.id === "auto" });
                  }}
                  className={cn(
                    "h-6 px-1.5 text-[10px] leading-none transition-colors disabled:opacity-50",
                    active
                      ? "bg-amber-500/20 text-amber-100"
                      : "text-white/50 hover:bg-white/5 hover:text-white/75",
                  )}
                >
                  {choice.label}
                </button>
              );
            })}
          </div>
        )}

        <Button
          type="button"
          size="sm"
          variant="outline"
          className="h-7 gap-1.5 px-2 text-[11px]"
          title={`История референсов: все версии картинок «${label}»`}
          aria-label={`История референсов: ${label}`}
          onClick={() => {
            setHistoryOpen(true);
            void checkQ.refetch();
          }}
        >
          <History className="h-3.5 w-3.5" />
          История
        </Button>
      </div>

      <Dialog
        open={dialogOpen}
        onOpenChange={(next) => {
          setDialogOpen(next);
          if (next) {
            void checkQ.refetch();
            void settingsQ.refetch();
          } else {
            restoreDocumentPointerEvents();
          }
        }}
      >
        <DialogContent className="z-[10110] max-h-[85vh] w-[min(96vw,620px)] overflow-y-auto p-4">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-1.5 text-sm">
              <ShieldCheck className="h-4 w-4" />
              Проверка: {label}
            </DialogTitle>
          </DialogHeader>

          <div className="flex flex-col gap-2.5">
            {/* Статус джобы, счётчики вердиктов и прогресс прогона */}
            <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 rounded-lg border border-border px-2 py-1.5 text-[11px]">
              <span>
                статус:{" "}
                <span className="font-medium">{JOB_LABELS[job?.status ?? "idle"]}</span>
              </span>
              <span className="text-white/30">·</span>
              <span className="text-emerald-300">pass {passCount}</span>
              <span className="text-white/30">·</span>
              <span className="text-red-300">fail {failCount}</span>
              <span className="text-white/30">·</span>
              <span className="text-muted-foreground">без вердикта {uncheckedCount}</span>
              {total > 0 ? (
                <span className="ml-auto text-[10px] text-amber-200">{progressLabel}</span>
              ) : null}
            </div>

            {/* Вариант проверки + число циклов */}
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-border px-2 py-1.5">
              <span className="text-[10px] uppercase tracking-wide text-muted-foreground">
                вариант
              </span>
              <div
                role="group"
                aria-label="Вариант проверки"
                className="flex overflow-hidden rounded-md border border-white/15"
              >
                {CHECK_MODE_CHOICES.map((choice) => (
                  <button
                    key={choice.id}
                    type="button"
                    aria-pressed={mode === choice.id}
                    disabled={saveMut.isPending}
                    title={choice.hint}
                    onClick={() => saveMut.mutate({ mode: choice.id, max_cycles: maxCycles })}
                    className={cn(
                      "h-6 px-2 text-[10px] leading-none transition-colors disabled:opacity-50",
                      mode === choice.id
                        ? "bg-amber-500/20 text-amber-100"
                        : "text-white/50 hover:bg-white/5 hover:text-white/75",
                    )}
                  >
                    {choice.label}
                  </button>
                ))}
              </div>
              <label
                className="flex items-center gap-1 text-[10px] text-muted-foreground"
                title="Сколько циклов «проверка → перегенерация → повторная проверка» делать за прогон (1..5)"
              >
                циклов
                <input
                  type="number"
                  inputMode="numeric"
                  min={MIN_CYCLES}
                  max={MAX_CYCLES}
                  step={1}
                  value={cyclesDraft}
                  disabled={saveMut.isPending}
                  aria-label="Число циклов проверки"
                  onChange={(event) => setCyclesDraft(event.target.value)}
                  onBlur={commitCycles}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") event.currentTarget.blur();
                  }}
                  className="h-6 w-11 rounded border border-white/15 bg-black/40 px-1 text-center text-[11px] text-white disabled:opacity-50"
                />
              </label>
              <span className="ml-auto text-[10px] text-muted-foreground">
                {mode === "notify"
                  ? "только вердикты, картинки не меняются"
                  : `перегенерация + повторная проверка, циклов ${maxCycles}`}
              </span>
            </div>

            {/* Механики и правила: свёрнуты, открываются по клику */}
            <details className="rounded-lg border border-border px-2 py-1.5">
              <summary className="cursor-pointer list-none text-[11px] font-medium">
                Механики проверки
                <span className="ml-1.5 text-[10px] font-normal text-muted-foreground">
                  реальный текст проверки, три реакции на ошибку
                </span>
              </summary>
              <div className="mt-1.5">
                <MechanicsSettings projectId={projectId} scope={scope} />
              </div>
            </details>

            <details className="rounded-lg border border-border px-2 py-1.5">
              <summary className="cursor-pointer list-none text-[11px] font-medium">
                Правила проверки (промт агента)
              </summary>
              <div className="mt-1.5">
                <CheckRulesEditor projectId={projectId} scope={scope} />
              </div>
            </details>

            {/* Запуск / стоп */}
            <div className="flex flex-wrap items-center gap-1.5">
              <Button
                type="button"
                size="sm"
                className="h-7 text-[11px]"
                disabled={running || runMut.isPending || validSelected.length === 0}
                onClick={() => runMut.mutate({ unitKeys: validSelected })}
                title="Проверить только отмеченные карточки"
              >
                Проверить выбранные
                {validSelected.length > 0 ? ` (${validSelected.length})` : ""}
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-7 text-[11px]"
                disabled={running || runMut.isPending}
                onClick={() => runMut.mutate({ unitKeys: null })}
                title="Проверить все карточки ноды"
              >
                Проверить всё
              </Button>
              {running ? (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="h-7 text-[11px]"
                  disabled={cancelMut.isPending}
                  onClick={() => cancelMut.mutate()}
                >
                  Стоп
                </Button>
              ) : (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="h-7 px-2"
                  disabled={checkQ.isFetching}
                  onClick={() => void checkQ.refetch()}
                  title="Обновить данные проверки"
                  aria-label="Обновить данные проверки"
                >
                  {checkQ.isFetching ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <RefreshCw className="h-3.5 w-3.5" />
                  )}
                </Button>
              )}
            </div>

            {checkQ.isError ? (
              <p className="text-[11px] text-destructive">
                Не удалось прочитать проверку: {errorMessageFromUnknown(checkQ.error)}
              </p>
            ) : null}

            {running ? (
              <div className="rounded-lg border border-amber-400/30 bg-amber-500/10 px-2 py-1.5">
                <p className="text-[11px] text-amber-200">
                  Проверка идёт · {progressLabel}
                </p>
                {total > 0 ? (
                  <div className="mt-1 h-1 overflow-hidden rounded bg-black/40">
                    <div
                      className="h-full bg-amber-400 transition-all"
                      style={{ width: `${progressPct}%` }}
                    />
                  </div>
                ) : null}
              </div>
            ) : null}

            {job?.status === "error" && job.error ? (
              <p className="rounded-lg border border-destructive/30 bg-destructive/10 px-2 py-1.5 text-[11px] text-destructive">
                {job.error}
              </p>
            ) : null}

            {data?.summary ? (
              <p className="rounded-lg border border-border px-2 py-1.5 text-[11px]">
                {data.summary}
              </p>
            ) : null}

            {/* Пустой стейт: проверок ещё не было */}
            {!hasChecked && (job?.status ?? "idle") === "idle" ? (
              <p className="text-[11px] text-muted-foreground">
                Проверка ещё не запускалась.
              </p>
            ) : null}

            {/* Выбор карточек для проверки */}
            <div className="flex flex-wrap items-center gap-1.5 border-t border-border pt-1.5">
              <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-muted-foreground">
                <input
                  type="checkbox"
                  className="h-3.5 w-3.5 accent-amber-400"
                  checked={allSelected}
                  disabled={units.length === 0}
                  onChange={toggleAllSelected}
                  aria-label="Выбрать все карточки для проверки"
                />
                выбрать все
              </label>
              <span className="text-[10px] text-muted-foreground">
                выбрано {validSelected.length} из {units.length}
              </span>
            </div>

            {checkQ.isLoading ? (
              <p className="text-[11px] text-muted-foreground">Загрузка проверки…</p>
            ) : units.length === 0 ? (
              <p className="text-[11px] text-muted-foreground">
                В этой ноде пока нет карточек для проверки.
              </p>
            ) : (
              <ul className="flex flex-col gap-1.5">
                {units.map((unit) => {
                  const open = expanded[unit.key] === true;
                  const applying = applyMut.isPending && applyMut.variables?.key === unit.key;
                  const problems = unit.problems ?? [];
                  const history = unit.history ?? [];
                  const thumbUrl = thumbOf(unit);
                  return (
                    <li
                      key={unit.key}
                      id={`node-check-unit-${unit.key}`}
                      className={cn(
                        "overflow-hidden rounded-lg border transition-colors",
                        rowBorderClass(unit.verdict),
                      )}
                    >
                      {/* Заголовок строки: чекбокс, превью, название, чип и «перегенерировать» */}
                      <div className="flex items-center gap-1.5 px-1.5 py-1">
                        <input
                          type="checkbox"
                          className="h-3.5 w-3.5 shrink-0 accent-amber-400"
                          checked={selectedSet.has(unit.key)}
                          onChange={() => toggleSelected(unit.key)}
                          aria-label={`Выбрать «${unit.title}» для проверки`}
                        />
                        <button
                          type="button"
                          className="flex min-w-0 flex-1 items-center gap-1.5 text-left"
                          aria-expanded={open}
                          title={open ? "Свернуть карточку" : "Ошибки, промт и история циклов"}
                          onClick={() =>
                            setExpanded((current) => ({ ...current, [unit.key]: !open }))
                          }
                        >
                          {thumbUrl ? (
                            <img
                              src={thumbUrl}
                              alt=""
                              width={28}
                              height={28}
                              loading="lazy"
                              className="h-7 w-7 shrink-0 rounded border border-white/15 object-cover"
                            />
                          ) : (
                            <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded border border-dashed border-white/15 text-[8px] uppercase leading-none text-white/30">
                              нет
                            </span>
                          )}
                          <span className="min-w-0 flex-1">
                            <span className="block truncate text-[11px] font-semibold leading-snug">
                              {unit.title}
                            </span>
                            <span className="flex flex-wrap items-center gap-x-1.5 gap-y-0 text-[10px] text-muted-foreground">
                              <span className="font-mono">{unit.key}</span>
                              {unit.score != null ? (
                                <span>оценка {unit.score.toFixed(2)}</span>
                              ) : null}
                              {unit.prompt_match === false ? (
                                <span className="text-red-300">не совпал с промтом</span>
                              ) : null}
                              {unit.checked_at ? <span>{shortDate(unit.checked_at)}</span> : null}
                              {unit.missing ? (
                                <span className="text-amber-300">картинки нет</span>
                              ) : null}
                            </span>
                          </span>
                          <span
                            className={cn(
                              "shrink-0 rounded-full border px-1.5 py-0.5 text-[10px] font-medium leading-none",
                              verdictChipClass(unit.verdict),
                            )}
                          >
                            {verdictLabel(unit.verdict)}
                          </span>
                          <ChevronDown
                            className={cn(
                              "h-3.5 w-3.5 shrink-0 text-white/50 transition-transform",
                              open && "rotate-180",
                            )}
                          />
                        </button>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-6 w-6 shrink-0 p-0"
                          disabled={running || applying}
                          aria-label={`Перегенерировать «${unit.title}»`}
                          title={
                            running
                              ? "Проверка идёт — дождись окончания"
                              : "Перегенерировать по промту агента и перепроверить"
                          }
                          onClick={() => applyMut.mutate(unit)}
                        >
                          {applying ? (
                            <Loader2 className="h-3 w-3 animate-spin" />
                          ) : (
                            <RefreshCw className="h-3 w-3" />
                          )}
                        </Button>
                      </div>

                      {/* Аккордеон: ошибки, промт перегенерации, история циклов */}
                      {open ? (
                        <div className="flex flex-col gap-1.5 border-t border-white/10 px-2 py-1.5">
                          <div>
                            <p className="text-[10px] font-semibold text-red-200">ошибки</p>
                            {problems.length > 0 ? (
                              <ul className="mt-0.5 list-disc space-y-0.5 pl-4 text-[10px] text-red-200/80">
                                {problems.map((problem, i) => (
                                  <li key={`${unit.key}-problem-${i}`}>{problem}</li>
                                ))}
                              </ul>
                            ) : (
                              <p className="mt-0.5 text-[10px] text-muted-foreground">
                                {unit.verdict === "pass"
                                  ? "Ошибок нет — карточка прошла проверку."
                                  : "Ошибок нет (карточка ещё не проверялась)."}
                              </p>
                            )}
                          </div>

                          <div>
                            <div className="flex items-center justify-between gap-2">
                              <p className="text-[10px] font-semibold text-amber-200">
                                промт для перегенерации
                              </p>
                              <Button
                                type="button"
                                size="sm"
                                variant="outline"
                                className="h-5 gap-1 px-1.5 text-[9px]"
                                disabled={!unit.regen_prompt}
                                title="Скопировать промт в буфер обмена"
                                onClick={() => void copyPrompt(unit.regen_prompt ?? "")}
                              >
                                <Copy className="h-2.5 w-2.5" />
                                копировать
                              </Button>
                            </div>
                            {unit.regen_prompt ? (
                              <p className="mt-0.5 whitespace-pre-wrap break-words rounded border border-white/10 bg-black/30 p-1.5 text-[10px] leading-snug text-amber-200/80">
                                {unit.regen_prompt}
                              </p>
                            ) : (
                              <p className="mt-0.5 text-[10px] text-muted-foreground">
                                Агент не вернул промт — перегенерация пойдёт по исходному промту
                                карточки.
                              </p>
                            )}
                          </div>

                          <div>
                            <p className="text-[10px] font-semibold">история циклов</p>
                            {history.length > 0 ? (
                              <ul className="mt-0.5 flex flex-col gap-1">
                                {history.map((item, i) => (
                                  <li
                                    key={`${unit.key}-history-${i}`}
                                    className="rounded border border-white/10 px-1.5 py-1 text-[10px]"
                                  >
                                    <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                                      <span className="font-mono text-white/70">
                                        цикл {item.cycle ?? i + 1}
                                      </span>
                                      <span
                                        className={cn(
                                          "rounded-full border px-1 py-0 text-[9px] font-medium leading-4",
                                          verdictChipClass(item.verdict ?? null),
                                        )}
                                      >
                                        {verdictLabel(item.verdict ?? null)}
                                      </span>
                                      {item.score != null ? (
                                        <span className="text-muted-foreground">
                                          оценка {item.score.toFixed(2)}
                                        </span>
                                      ) : null}
                                      {item.checked_at ? (
                                        <span className="text-muted-foreground">
                                          {shortDate(item.checked_at)}
                                        </span>
                                      ) : null}
                                    </div>
                                    {(item.problems ?? []).length > 0 ? (
                                      <p className="mt-0.5 text-red-200/70">
                                        {item.problems?.join("; ")}
                                      </p>
                                    ) : null}
                                  </li>
                                ))}
                              </ul>
                            ) : (
                              <p className="mt-0.5 text-[10px] text-muted-foreground">
                                Истории циклов нет — она появится после перегенераций.
                              </p>
                            )}
                          </div>
                        </div>
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </DialogContent>
      </Dialog>

      <NodeCheckHistoryDialog
        open={historyOpen}
        onOpenChange={setHistoryOpen}
        projectId={projectId}
        scope={scope}
        label={label}
        units={units}
        onJumpToUnit={jumpToUnit}
      />
    </>
  );
}

/**
 * Галерея «Истории референсов»: все версии картинок ноды из артефактов и
 * `<каталог>/history` (архивные), сгруппированные по единице. Клик по превью —
 * лайтбокс с полным файлом, ←/→ листают, Esc закрывает. Скачивание — прямой
 * `download_url` (сервер отдаёт Content-Disposition: attachment).
 */
function NodeCheckHistoryDialog({
  open,
  onOpenChange,
  projectId,
  scope,
  label,
  units,
  onJumpToUnit,
}: {
  open: boolean;
  onOpenChange: (next: boolean) => void;
  projectId: number;
  scope: NodeCheckScope;
  label: string;
  units: NodeCheckUnit[];
  onJumpToUnit: (unitKey: string) => void;
}) {
  const [unitFilter, setUnitFilter] = useState("");
  const [lightboxIndex, setLightboxIndex] = useState<number | null>(null);
  const lastErrorRef = useRef<string | null>(null);

  const historyQ = useQuery<NodeCheckHistoryResponse>({
    queryKey: ["node-check-history", projectId, scope, unitFilter],
    queryFn: () => api.getNodeCheckHistory(projectId, scope, unitFilter || null),
    enabled: open && Number.isFinite(projectId),
    staleTime: 0,
    retry: false,
  });

  const items = historyQ.data?.items ?? [];
  const total = historyQ.data?.total ?? items.length;

  const unitTitles = useMemo(() => {
    const map = new Map<string, string>();
    for (const unit of units) map.set(unit.key, unit.title);
    return map;
  }, [units]);

  /** Варианты фильтра: известные единицы ноды + всё, что встретилось в истории. */
  const unitOptions = useMemo(() => {
    const seen = new Map<string, string>();
    for (const unit of units) seen.set(unit.key, unit.title);
    for (const item of items) if (!seen.has(item.unit_key)) seen.set(item.unit_key, item.code);
    return [...seen.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  }, [units, items]);

  const groups = useMemo(() => {
    const map = new Map<string, NodeCheckHistoryItem[]>();
    for (const item of items) {
      const list = map.get(item.unit_key) ?? [];
      list.push(item);
      map.set(item.unit_key, list);
    }
    return [...map.entries()];
  }, [items]);

  /** Плоский порядок для лайтбокса: совпадает с порядком групп и карточек. */
  const flat = useMemo(() => groups.flatMap(([, groupItems]) => groupItems), [groups]);
  const lightboxOpen = lightboxIndex != null;
  const current = lightboxIndex != null ? flat[lightboxIndex] : undefined;

  // Ошибку 4xx/5xx показываем тостом один раз на сообщение, а не на рендер.
  useEffect(() => {
    if (!historyQ.isError) {
      lastErrorRef.current = null;
      return;
    }
    const message = errorMessageFromUnknown(historyQ.error);
    if (lastErrorRef.current === message) return;
    lastErrorRef.current = message;
    toast.error(message);
  }, [historyQ.isError, historyQ.error]);

  // ←/→ листают, Esc закрывает. capture — чтобы Radix-диалог под лайтбоксом
  // не закрылся тем же Esc.
  useEffect(() => {
    if (!lightboxOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        setLightboxIndex(null);
      } else if (event.key === "ArrowLeft") {
        event.preventDefault();
        event.stopPropagation();
        setLightboxIndex((index) =>
          index == null ? index : (index - 1 + flat.length) % flat.length,
        );
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        event.stopPropagation();
        setLightboxIndex((index) =>
          index == null ? index : (index + 1) % flat.length,
        );
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [lightboxOpen, flat.length]);

  const stepLightbox = (delta: 1 | -1) => {
    setLightboxIndex((index) =>
      index == null ? index : (index + delta + flat.length) % flat.length,
    );
  };

  return (
    <>
      <Dialog
        open={open}
        onOpenChange={(next) => {
          onOpenChange(next);
          if (!next) {
            setLightboxIndex(null);
            restoreDocumentPointerEvents();
          }
        }}
      >
        <DialogContent
          className="z-[10110] max-h-[86vh] w-[min(96vw,980px)] overflow-y-auto p-4"
          // Лайтбокс живёт отдельным порталом в body: клики по нему для Radix —
          // «снаружи», без этого галерея закрывалась бы вместе с просмотром.
          onPointerDownOutside={(event) => {
            if (lightboxOpen) event.preventDefault();
          }}
          onFocusOutside={(event) => {
            if (lightboxOpen) event.preventDefault();
          }}
        >
          <DialogHeader>
            <DialogTitle className="flex items-center gap-1.5 text-sm">
              <History className="h-4 w-4" />
              История референсов: {label}
            </DialogTitle>
          </DialogHeader>

          <div className="flex flex-col gap-2.5">
            {/* Фильтр по единице + обновление + счётчики */}
            <div className="flex flex-wrap items-center gap-1.5">
              <label className="flex items-center gap-1.5 text-[10px] uppercase tracking-wide text-muted-foreground">
                единица
                <select
                  value={unitFilter}
                  aria-label="Фильтр истории по единице ноды"
                  className="h-7 max-w-[260px] rounded-lg border border-white/10 bg-black/40 px-2 text-[11px] normal-case tracking-normal text-white"
                  onChange={(event) => {
                    setUnitFilter(event.target.value);
                    setLightboxIndex(null);
                  }}
                >
                  <option value="">все ({unitOptions.length})</option>
                  {unitOptions.map(([key, title]) => (
                    <option key={key} value={key}>
                      {key} — {title}
                    </option>
                  ))}
                </select>
              </label>
              <span className="text-[10px] text-muted-foreground">
                {historyQ.isLoading ? "загружаем…" : `${items.length} из ${total}`}
              </span>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="ml-auto h-7 gap-1 px-2 text-[11px]"
                disabled={historyQ.isFetching}
                onClick={() => void historyQ.refetch()}
                title="Обновить историю референсов"
              >
                {historyQ.isFetching ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <RefreshCw className="h-3.5 w-3.5" />
                )}
                обновить
              </Button>
            </div>

            {historyQ.isError ? (
              <p className="rounded-lg border border-destructive/30 bg-destructive/10 px-2 py-1.5 text-[11px] text-destructive">
                Не удалось прочитать историю: {errorMessageFromUnknown(historyQ.error)}
              </p>
            ) : null}

            {historyQ.isLoading ? (
              <div className="grid grid-cols-2 gap-2 min-[520px]:grid-cols-3 min-[820px]:grid-cols-4">
                {Array.from({ length: 8 }).map((_, i) => (
                  <div
                    key={`history-skeleton-${i}`}
                    className="h-28 animate-pulse rounded-lg border border-white/10 bg-white/5"
                  />
                ))}
              </div>
            ) : items.length === 0 ? (
              <p className="rounded-lg border border-border px-2 py-3 text-center text-[11px] text-muted-foreground">
                {unitFilter
                  ? "У этой единицы референсов пока нет."
                  : "Референсов пока нет — они появятся после генерации или перегенерации карточек."}
              </p>
            ) : (
              <div className="flex flex-col gap-3">
                {groups.map(([unitKey, groupItems]) => (
                  <section key={unitKey}>
                    <div className="mb-1 flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5">
                      <button
                        type="button"
                        className="font-mono text-[11px] text-amber-200 hover:underline"
                        title="Показать эту карточку в панели проверки"
                        onClick={() => onJumpToUnit(unitKey)}
                      >
                        {unitKey}
                      </button>
                      <span
                        className="truncate text-[11px] text-white/70"
                        title={unitTitles.get(unitKey) ?? unitKey}
                      >
                        {unitTitles.get(unitKey) ?? groupItems[0]?.code ?? ""}
                      </span>
                      <span className="text-[10px] text-muted-foreground">
                        · {groupItems.length} {refsWord(groupItems.length)}
                      </span>
                    </div>
                    <div className="grid grid-cols-2 gap-2 min-[520px]:grid-cols-3 min-[820px]:grid-cols-4">
                      {groupItems.map((item, itemIndex) => {
                        const flatIndex = flat.indexOf(item);
                        return (
                          <div
                            key={`${unitKey}-${item.path ?? item.code}-${itemIndex}`}
                            className="group relative overflow-hidden rounded-lg border border-white/10 bg-black/30"
                          >
                            <button
                              type="button"
                              className="block w-full"
                              title="Открыть крупно"
                              aria-label={`Открыть крупно ${item.unit_key} ${item.code}`}
                              onClick={() => setLightboxIndex(flatIndex >= 0 ? flatIndex : null)}
                            >
                              {item.exists === false ? (
                                <span className="flex h-24 w-full items-center justify-center text-[10px] text-amber-300">
                                  файла нет
                                </span>
                              ) : (
                                <img
                                  src={item.url}
                                  alt={`${item.unit_key} — ${item.code}`}
                                  loading="lazy"
                                  className="h-24 w-full object-cover transition-transform group-hover:scale-[1.02]"
                                />
                              )}
                            </button>
                            <a
                              href={item.download_url ?? item.full_url ?? item.url}
                              download
                              className="absolute right-1 top-1 flex h-6 w-6 items-center justify-center rounded border border-white/20 bg-black/70 text-white/80 hover:bg-black/90 hover:text-white"
                              title="Скачать референс"
                              aria-label={`Скачать референс ${item.code}`}
                            >
                              <Download className="h-3 w-3" />
                            </a>
                            {item.archived ? (
                              <span className="absolute left-1 top-1 rounded border border-white/20 bg-black/70 px-1 text-[9px] leading-4 text-white/70">
                                архив
                              </span>
                            ) : null}
                            <div className="px-1.5 py-1">
                              <div className="flex items-center justify-between gap-1">
                                <span
                                  className="truncate text-[10px] text-white/70"
                                  title={item.created_at ?? undefined}
                                >
                                  {historyWhen(item)}
                                </span>
                                {item.verdict ? (
                                  <span
                                    className={cn(
                                      "shrink-0 rounded-full border px-1 py-0 text-[9px] font-medium leading-4",
                                      verdictChipClass(item.verdict),
                                    )}
                                  >
                                    {verdictLabel(item.verdict)}
                                  </span>
                                ) : null}
                              </div>
                              <div className="flex items-center justify-between gap-1 text-[9px] text-muted-foreground">
                                <span>{formatSize(item.size)}</span>
                                {item.score != null ? (
                                  <span>оценка {item.score.toFixed(2)}</span>
                                ) : null}
                              </div>
                              <p
                                className="truncate font-mono text-[9px] text-white/35"
                                title={item.path ?? undefined}
                              >
                                {item.code}
                              </p>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </section>
                ))}
              </div>
            )}
          </div>
        </DialogContent>
      </Dialog>

      {lightboxOpen && current
        ? createPortal(
            <div
              role="dialog"
              aria-modal="true"
              aria-label={`Просмотр референса ${current.unit_key} ${current.code}`}
              // Radix держит body {pointer-events:none}: без явного auto портал не кликается.
              style={{ pointerEvents: "auto" }}
              className="fixed inset-0 z-[10130] flex flex-col bg-black/95"
            >
              <div className="flex flex-wrap items-center gap-2 px-3 py-2">
                <span className="min-w-0 flex-1 truncate text-[11px] text-white/80">
                  {current.unit_key} · {current.code} · {historyWhen(current)}
                  {current.archived ? " · архив" : ""} · {formatSize(current.size)}
                  {current.checked_at ? ` · проверен ${shortDate(current.checked_at)}` : ""}
                </span>
                <a
                  href={current.download_url ?? current.full_url ?? current.url}
                  download
                  className="flex h-7 items-center gap-1 rounded-md border border-white/20 px-2 text-[11px] text-white/80 hover:border-white/40 hover:text-white"
                  title="Скачать референс"
                >
                  <Download className="h-3.5 w-3.5" />
                  скачать
                </a>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="h-7 w-7 p-0"
                  aria-label="Закрыть просмотр"
                  title="Закрыть (Esc)"
                  onClick={() => setLightboxIndex(null)}
                >
                  <X className="h-3.5 w-3.5" />
                </Button>
              </div>

              <div
                className="relative flex min-h-0 flex-1 items-center justify-center px-10 pb-2"
                onClick={() => setLightboxIndex(null)}
              >
                {flat.length > 1 ? (
                  <button
                    type="button"
                    className="absolute left-2 top-1/2 flex h-10 w-10 -translate-y-1/2 items-center justify-center rounded-full border border-white/20 bg-black/60 text-white/80 hover:bg-black/80 hover:text-white"
                    aria-label="Предыдущий референс"
                    title="Предыдущий (←)"
                    onClick={(event) => {
                      event.stopPropagation();
                      stepLightbox(-1);
                    }}
                  >
                    <ChevronLeft className="h-5 w-5" />
                  </button>
                ) : null}
                <img
                  src={current.full_url ?? current.url}
                  alt={`${current.unit_key} — ${current.code}`}
                  className="max-h-full max-w-full object-contain"
                  onClick={(event) => event.stopPropagation()}
                />
                {flat.length > 1 ? (
                  <button
                    type="button"
                    className="absolute right-2 top-1/2 flex h-10 w-10 -translate-y-1/2 items-center justify-center rounded-full border border-white/20 bg-black/60 text-white/80 hover:bg-black/80 hover:text-white"
                    aria-label="Следующий референс"
                    title="Следующий (→)"
                    onClick={(event) => {
                      event.stopPropagation();
                      stepLightbox(1);
                    }}
                  >
                    <ChevronRight className="h-5 w-5" />
                  </button>
                ) : null}
              </div>

              <div className="px-3 pb-2 text-center text-[10px] text-white/45">
                {(lightboxIndex ?? 0) + 1} / {flat.length} · ← → листать · Esc закрыть
                {current.prompt
                  ? ` · промт ${current.prompt_chars ?? current.prompt.length} симв.`
                  : ""}
              </div>
            </div>,
            document.body,
          )
        : null}
    </>
  );
}
