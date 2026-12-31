"use client";

import { useCallback, useSyncExternalStore } from "react";
import { getProjectCommand, subscribeProjectCommands } from "@/lib/project-command-state";

export function useProjectCommand(projectId: number | null | undefined) {
  const snapshot = useCallback(() => getProjectCommand(projectId), [projectId]);
  return useSyncExternalStore(subscribeProjectCommands, snapshot, () => null);
}
