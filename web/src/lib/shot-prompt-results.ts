import type { FrameDTO } from "./types.ts";

export interface ShotPromptResult {
  key: string;
  scene: string;
  id: string;
  start: string;
  end: string;
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function text(...values: unknown[]): string {
  return values.find((value): value is string => typeof value === "string" && Boolean(value.trim())) ?? "";
}

/** Read saved prompts verbatim; never assemble or generate them in the browser. */
export function shotPromptResults(frames: Pick<FrameDTO, "id" | "number" | "attrs">[]): ShotPromptResult[] {
  return [...frames].sort((a, b) => a.number - b.number).flatMap((frame) => {
    if (frame.attrs.archived || frame.number >= 1_000_000) return [];
    const shots = frame.attrs["кадры"];
    if (!Array.isArray(shots)) return [];
    return shots.map((value, index) => {
      const shot = record(value);
      const contract = record(shot.image_prompt);
      return {
        key: `${frame.id}:${index}`,
        scene: String(shot["сцена"] ?? frame.attrs["сцена"] ?? frame.number),
        id: String(shot.id ?? `S${frame.number}-K${index + 1}`),
        start: text(shot["промт_картинки"], record(contract.start).prompt, shot["промт_старт"]),
        end: text(shot["промт_картинки_конец"], record(contract.end).prompt, shot["промт_конец"]),
      };
    });
  });
}
