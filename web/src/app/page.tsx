"use client";

import { useEffect, useState } from "react";
import { SlidersHorizontal, X } from "lucide-react";
import { AppShell } from "@/components/shell/app-shell";
import { VideoStyleMenu } from "@/components/shell/video-style-menu";
import { SiteEntryGate } from "@/components/shell/site-entry-gate";
import { ProjectSidebar } from "@/components/sidebar/project-sidebar";
import { StreamsPanel } from "@/components/inspector/streams-panel";
import { useQuery } from "@tanstack/react-query";
import { StudioWorkspace } from "@/components/studio/studio-workspace";
import { OutseeCreateWorkspace } from "@/components/outsee/outsee-create-workspace";
import { GptWorkspace } from "@/components/gpt/gpt-workspace";
import { OrchestratorPanel } from "@/components/orchestrator/orchestrator-panel";
import { useGlobalEvents } from "@/hooks/use-bus";
import { usePersistedState } from "@/hooks/use-persisted-state";
import { useMediaQuery, NARROW_QUERY } from "@/hooks/use-media-query";
import { api } from "@/lib/api";

function HomePageInner() {
  const [selectedProjectId, setSelectedProjectId] = usePersistedState<number | null>(
    "vp-studio-selected-project-id",
    null,
  );
  const [selectedNodeKey, setSelectedNodeKey] = useState<string | null>(null);
  const [sidebarCollapsed, setSidebarCollapsed] = usePersistedState(
    "vp-studio-sidebar-collapsed",
    false,
  );
  const [studioOpen, setStudioOpen] = useState(false);
  const [outseeOpen, setOutseeOpen] = useState(false);
  const [gptOpen, setGptOpen] = useState(false);
  // На телефоне панель проектов — выдвижной ящик поверх канваса, а не колонка.
  const isNarrow = useMediaQuery(NARROW_QUERY);
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);

  useGlobalEvents();

  useEffect(() => {
    const openSidebar = () => {
      if (isNarrow) setMobileSidebarOpen(true);
      else setSidebarCollapsed(false);
    };
    const toggleSidebar = () => {
      if (isNarrow) setMobileSidebarOpen((v) => !v);
      else setSidebarCollapsed((v) => !v);
    };
    window.addEventListener("studio-open-projects-sidebar", openSidebar);
    window.addEventListener("studio-toggle-projects-sidebar", toggleSidebar);
    return () => {
      window.removeEventListener("studio-open-projects-sidebar", openSidebar);
      window.removeEventListener("studio-toggle-projects-sidebar", toggleSidebar);
    };
  }, [isNarrow, setSidebarCollapsed]);

  // Сменили ширину окна на десктопную — ящик больше не нужен.
  useEffect(() => {
    if (!isNarrow) setMobileSidebarOpen(false);
  }, [isNarrow]);

  useEffect(() => {
    const openOutsee = (ev: Event) => {
      const detail = (ev as CustomEvent<{ projectId?: number | null }>).detail;
      if (detail?.projectId != null) setSelectedProjectId(detail.projectId);
      setOutseeOpen(true);
    };
    window.addEventListener("studio-open-outsee", openOutsee);
    return () => window.removeEventListener("studio-open-outsee", openOutsee);
  }, [setSelectedProjectId]);

  useEffect(() => {
    const openGpt = () => setGptOpen(true);
    window.addEventListener("studio-open-gpt", openGpt);
    return () => window.removeEventListener("studio-open-gpt", openGpt);
  }, []);

  // Оркестратор создал проект → выделяем его в пайплайне.
  useEffect(() => {
    const onSelectProject = (ev: Event) => {
      const detail = (ev as CustomEvent<{ projectId?: number | null }>).detail;
      // null — текущий проект удалён оркестратором: снять выделение,
      // чтобы канвас не держал граф удалённого проекта.
      if (detail?.projectId === undefined) return;
      setSelectedProjectId(detail.projectId);
      setSelectedNodeKey(null);
      setStudioOpen(false);
      setMobileSidebarOpen(false);
    };
    window.addEventListener("studio-select-project", onSelectProject);
    return () => window.removeEventListener("studio-select-project", onSelectProject);
  }, [setSelectedProjectId]);

  // Ссылка /?chat=open ведёт на открытие окна ИИ-агента:
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("chat") !== "open") return;
    params.delete("chat");
    const rest = params.toString();
    window.history.replaceState(null, "", rest ? `/?${rest}` : "/");
    const timer = window.setTimeout(() => {
      window.dispatchEvent(new CustomEvent("studio-toggle-orchestrator"));
    }, 0);
    return () => window.clearTimeout(timer);
  }, []);

  // «Начать проект» с лендинга приходит сюда как /?new=1 — открываем окно нового
  // проекта и убираем параметр из адреса, чтобы F5 не открывал окно снова.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("new") !== "1") return;
    window.history.replaceState(null, "", "/");
    const t = window.setTimeout(() => {
      window.dispatchEvent(new CustomEvent("studio-open-new-project"));
    }, 400);
    return () => window.clearTimeout(t);
  }, []);

  const onSelectNode = (key: string | null) => {
    setSelectedNodeKey(key);
  };

  return (
    <AppShell>
      <div className="flex h-full min-h-0 w-full min-w-0">
        <ProjectSidebar
          selectedProjectId={selectedProjectId}
          onSelect={(id) => {
            setSelectedProjectId(id);
            setSelectedNodeKey(null);
            setStudioOpen(false);
            setMobileSidebarOpen(false);
          }}
          collapsed={isNarrow ? !mobileSidebarOpen : sidebarCollapsed}
          onToggleCollapsed={() => {
            if (isNarrow) setMobileSidebarOpen((v) => !v);
            else setSidebarCollapsed((c) => !c);
          }}
        />
        <main className="relative min-h-0 min-w-0 flex-1 overflow-hidden">
          <StudioWorkspace
            projectId={selectedProjectId}
            selectedNodeKey={selectedNodeKey}
            onSelectNode={onSelectNode}
            studioOpen={studioOpen}
            onStudioOpenChange={setStudioOpen}
          />
          {selectedProjectId != null && (
            <div className="absolute left-2 top-2 z-30 sm:left-4 sm:top-4">
              <VideoStyleMenu key={selectedProjectId} projectId={selectedProjectId} />
            </div>
          )}
          <StreamsFloat projectId={selectedProjectId} narrow={isNarrow} />
        </main>
      </div>
      <OrchestratorPanel projectId={selectedProjectId} />
      <OutseeCreateWorkspace
        open={outseeOpen}
        onOpenChange={setOutseeOpen}
        projectId={selectedProjectId}
      />
      <GptWorkspace
        open={gptOpen}
        onOpenChange={setGptOpen}
      />
    </AppShell>
  );
}

function StreamsFloat({ projectId, narrow }: { projectId: number | null; narrow: boolean }) {
  const project = useQuery({
    queryKey: ["project", projectId],
    queryFn: () => api.getProject(projectId!),
    enabled: projectId != null,
  });
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!narrow) setOpen(false);
  }, [narrow]);
  if (projectId == null) return null;
  // На телефоне панель потоков по умолчанию свёрнута в кнопку: иначе она закрывает канвас.
  if (narrow && !open) {
    return (
      <div className="pointer-events-none absolute right-2 top-2 z-30">
        <button
          type="button"
          onClick={() => setOpen(true)}
          className="pointer-events-auto flex h-10 items-center gap-1.5 rounded-xl border border-sky-500/30 bg-zinc-900/90 px-3 text-[12px] text-sky-100 shadow-lg backdrop-blur-md active:scale-95"
          aria-label="Потоки"
        >
          <SlidersHorizontal className="h-4 w-4" />
          Потоки
        </button>
      </div>
    );
  }
  return (
    <div
      className={
        narrow
          ? "pointer-events-none fixed inset-x-2 bottom-[calc(64px+env(safe-area-inset-bottom,0px))] z-30"
          : "pointer-events-none absolute right-4 top-4 z-30 w-[300px] max-xl:top-24"
      }
    >
      <div
        className={
          "pointer-events-auto flex flex-col gap-3 overflow-y-auto rounded-2xl border border-sky-500/25 bg-zinc-900/95 p-3.5 shadow-lg backdrop-blur-md " +
          (narrow ? "max-h-[60dvh]" : "max-h-[calc(100vh-2rem)]")
        }
      >
        {narrow ? (
          <div className="flex items-center justify-between gap-2">
            <span className="text-[12px] font-medium text-sky-100">Потоки</span>
            <button
              type="button"
              onClick={() => setOpen(false)}
              className="flex h-8 w-8 items-center justify-center rounded-lg text-zinc-400 hover:bg-white/[0.06] hover:text-white"
              aria-label="Свернуть потоки"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        ) : null}
        <div id="vp-right-controls" />
        <StreamsPanel project={project.data ?? null} hideTextModels bare />
      </div>
    </div>
  );
}

export default function HomePage() {
  return (
    <SiteEntryGate>
      <HomePageInner />
    </SiteEntryGate>
  );
}
