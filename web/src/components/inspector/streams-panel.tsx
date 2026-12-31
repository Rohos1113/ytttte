"use client";

import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Layers, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { errorMessageFromUnknown } from "@/lib/error-message";
import { api } from "@/lib/api";
import type { ProjectDetail } from "@/lib/types";
import { useFormat, useT } from "@/i18n/provider";

type RuntimeStreams = {
  worker_max_parallel: number;
  default_outsee_streams: number;
  default_check_streams: number;
  worker_busy?: number;
  create_max_parallel_outsee?: number;
  limits?: { worker_max_parallel?: [number, number] };
};

function StreamButtons({
  values,
  local,
  disabled,
  onPick,
}: {
  values: number[];
  local: number;
  disabled?: boolean;
  onPick: (n: number) => void;
}) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {values.map((n) => (
        <button
          key={n}
          type="button"
          disabled={disabled}
          onClick={() => onPick(n)}
          className={
            "h-8 min-w-8 rounded-lg px-2.5 text-sm font-semibold transition-all duration-150 " +
            (local === n
              ? "bg-emerald-600 text-white shadow-md shadow-emerald-500/20 border border-emerald-400/50 scale-105"
              : "bg-zinc-800/80 text-zinc-300 hover:bg-zinc-700 hover:text-white border border-zinc-700/60")
          }
        >
          {n}
        </button>
      ))}
    </div>
  );
}

/** Отдельный блок потоков: глобальная параллель проектов + per-project Outsee/check. */
export function StreamsPanel({ project, hideTextModels = false, bare = false }: { project: ProjectDetail | null; hideTextModels?: boolean; bare?: boolean }) {
  const t = useT("studio-extra");
  const fmt = useFormat();
  const qc = useQueryClient();
  const runtime = useQuery({
    queryKey: ["runtime-streams"],
    queryFn: () => api.getRuntimeStreams(),
    refetchInterval: 8000,
  });

  const cfg = (runtime.data || {}) as RuntimeStreams;
  const workerMax = cfg.limits?.worker_max_parallel?.[1] ?? 10;
  const workerCur = Math.max(1, Math.min(workerMax, Number(cfg.worker_max_parallel ?? 1) || 1));
  const [workerLocal, setWorkerLocal] = useState(workerCur);

  useEffect(() => {
    setWorkerLocal(workerCur);
  }, [workerCur]);

  const patchGlobal = useMutation({
    mutationFn: (body: Partial<RuntimeStreams>) => api.patchRuntimeStreams(body),
    onSuccess: (data, vars) => {
      if (vars.worker_max_parallel != null) {
        toast.success(t("Параллель проектов: {n}", { n: vars.worker_max_parallel }));
      } else if (vars.default_outsee_streams != null) {
        toast.success(t("Потоки по умолчанию: {n}", { n: vars.default_outsee_streams }));
      } else if (vars.default_check_streams != null) {
        toast.success(`Default check: ${vars.default_check_streams}`);
      }
      void qc.invalidateQueries({ queryKey: ["runtime-streams"] });
      void qc.setQueryData(["runtime-streams"], data);
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const meta = (project?.meta || {}) as Record<string, unknown>;
  const outseeRaw = meta.outsee_streams ?? meta.img_streams ?? cfg.default_outsee_streams ?? 1;
  const outseeCur = Math.max(0, Math.min(4, Number(outseeRaw)));
  const checkRaw = meta.check_streams ?? cfg.default_check_streams ?? 2;
  const checkCur = Math.max(0, Math.min(10, Number(checkRaw)));
  const [outseeLocal, setOutseeLocal] = useState(
    Number.isFinite(outseeCur) ? outseeCur : 1,
  );
  const [checkLocal, setCheckLocal] = useState(
    Number.isFinite(checkCur) ? checkCur : 2,
  );
  // Пока PATCH только что сохранён — не откатывать local из stale refetch.
  const outseeHoldUntilRef = useRef(0);
  const checkHoldUntilRef = useRef(0);

  useEffect(() => {
    if (Date.now() < outseeHoldUntilRef.current) return;
    if (Number.isFinite(outseeCur)) setOutseeLocal(outseeCur);
  }, [outseeCur]);
  useEffect(() => {
    if (Date.now() < checkHoldUntilRef.current) return;
    if (Number.isFinite(checkCur)) setCheckLocal(checkCur);
  }, [checkCur]);

  const patchProject = useMutation({
    mutationFn: (body: { meta: Record<string, number> }) => {
      if (!project) throw new Error(t("Нет проекта"));
      return api.patchProject(project.id, body);
    },
    onSuccess: (data, vars) => {
      const m = vars.meta;
      if (m.img_streams != null || m.outsee_streams != null) {
        const n = Number(m.img_streams ?? m.outsee_streams);
        toast.success(
          n === 0
            ? t("Потоки генерации: 0 (без генерации)")
            : t("Потоки генерации (проект): {n}", { n }),
        );
        outseeHoldUntilRef.current = Date.now() + 8000;
      }
      if (m.check_streams != null) {
        toast.success(
          m.check_streams === 0
            ? t("Потоки проверки: 0")
            : t("Потоки проверки (проект): {n}", { n: m.check_streams }),
        );
        checkHoldUntilRef.current = Date.now() + 8000;
      }
      if (project) {
        // Optimistic: сразу пишем meta в кэш — иначе refetch/старый project
        // откатывает кнопки потоков на default=1.
        qc.setQueryData<ProjectDetail>(["project", project.id], (prev) => {
          const base = data ?? prev;
          if (!base) return prev;
          return {
            ...base,
            meta: {
              ...(base.meta || {}),
              ...m,
            },
          };
        });
        void qc.invalidateQueries({ queryKey: ["project", project.id] });
      }
    },
    onError: (e) => toast.error(errorMessageFromUnknown(e)),
  });

  const busy = Number(cfg.worker_busy ?? 0);
  const pending = patchGlobal.isPending || patchProject.isPending || runtime.isLoading;

  return (
    <div className={bare ? "flex flex-col gap-3" : "flex flex-col gap-3 rounded-2xl border border-sky-500/25 bg-zinc-900/80 p-3.5 shadow-lg"}>
      <div className="flex items-center gap-2 text-sm font-bold uppercase tracking-wider text-sky-300">
        <Layers className="h-4 w-4" />
        {t("Потоки генерации")}
        {pending ? <Loader2 className="h-3.5 w-3.5 animate-spin opacity-70" /> : null}
      </div>
      <p className="text-sm leading-relaxed text-zinc-400">
        {t("Проекты — для всех, картинки и проверка — для текущего.")}
      </p>

      <div className="rounded-xl border border-zinc-800 bg-zinc-950/60 p-3">
        <div className="mb-1 flex items-center justify-between gap-2">
          <div className="text-sm font-semibold text-zinc-100">{t("Параллель проектов")}</div>
          <span className="text-sm font-mono font-medium text-sky-400">
            {t("занято {busy}/{total}", { busy, total: workerLocal })}
          </span>
        </div>
        <p className="mb-2.5 text-sm leading-relaxed text-zinc-400">
          {t("Максимум одновременно выполняемых шагов. В каждом проекте — одна активная нода.")}
        </p>
        <StreamButtons
          values={Array.from({ length: workerMax }, (_, i) => i + 1)}
          local={workerLocal}
          disabled={patchGlobal.isPending}
          onPick={(n) => {
            setWorkerLocal(n);
            patchGlobal.mutate({ worker_max_parallel: n });
          }}
        />
      </div>

      {project ? (
        <>
          <div className="rounded-xl border border-zinc-800 bg-zinc-950/60 p-3">
            <div className="mb-1 flex items-center justify-between gap-2">
              <div className="mb-1 text-sm font-semibold text-zinc-100">{t("Картинки + Видео")}</div>
              <span className="text-sm font-mono font-medium text-sky-400">
                {outseeLocal}{" "}
                {t(fmt.plural(outseeLocal, { one: "поток", few: "потока", many: "потоков", other: "потоков" }))}
              </span>
            </div>
            <p className="mb-2.5 text-sm leading-relaxed text-zinc-400">
              {t("Общий максимум одновременно создаваемых картинок и видео в этом проекте. 0 — генерация выключена.")}
            </p>
            <StreamButtons
              values={[0, 1, 2, 3, 4]}
              local={outseeLocal}
              disabled={patchProject.isPending}
              onPick={(n) => {
                setOutseeLocal(n);
                patchProject.mutate({
                  meta: { img_streams: n, outsee_streams: n },
                });
              }}
            />
          </div>

          {!hideTextModels && (
          <div className="rounded-xl border border-zinc-800 bg-zinc-950/60 p-3">
            <div className="mb-1 text-sm font-semibold text-zinc-100">{t("Текстовые модели")}</div>
            <p className="mb-2.5 text-sm leading-relaxed text-zinc-400">
              {t("Параллельных проверок кадров (0–10).")}
            </p>
            <StreamButtons
              values={[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]}
              local={checkLocal}
              disabled={patchProject.isPending}
              onPick={(n) => {
                setCheckLocal(n);
                patchProject.mutate({ meta: { check_streams: n } });
              }}
            />
          </div>
          )}
        </>
      ) : (
        <p className="text-sm text-zinc-400">
          {t("Выберите проект слева, чтобы настроить потоки генерации.")}
        </p>
      )}
    </div>
  );
}
