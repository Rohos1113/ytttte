export type ProjectCommand = { kind: "start"; nodeKey: string } | { kind: "stop" };

const commands = new Map<number, ProjectCommand>();
const completions = new Map<number, Promise<void>>();
const listeners = new Set<() => void>();

export function getProjectCommand(projectId: number | null | undefined): ProjectCommand | null {
  return projectId == null ? null : commands.get(projectId) ?? null;
}

export function subscribeProjectCommands(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

function notify() {
  for (const listener of listeners) listener();
}

/** Lock before invoking any async preparation; keep backend execution status authoritative. */
export async function runProjectCommand(
  projectId: number,
  command: ProjectCommand,
  request: (isCurrent: () => boolean) => Promise<unknown>,
): Promise<void> {
  const existing = commands.get(projectId);
  if (existing && !(command.kind === "stop" && existing.kind === "start")) return;
  const preceding = completions.get(projectId);
  let complete!: () => void;
  const completion = new Promise<void>((resolve) => { complete = resolve; });
  completions.set(projectId, completion);
  commands.set(projectId, command);
  notify();
  try {
    if (command.kind === "stop" && preceding) await preceding;
    await request(() => commands.get(projectId) === command);
  } finally {
    complete();
    if (commands.get(projectId) === command) {
      commands.delete(projectId);
      completions.delete(projectId);
      notify();
    }
  }
}
