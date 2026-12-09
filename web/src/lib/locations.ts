import { http } from "@/lib/api";

export interface LocationEditable { name: string; description: string; prompt: string }

/** Canvas order of the single 2×2 location sheet, matches background_sheets.POSITIONS. */
export type LocationSheetPosition = "top-left" | "top-right" | "bottom-left" | "bottom-right";
export const LOCATION_SHEET_POSITIONS: readonly LocationSheetPosition[] = ["top-left", "top-right", "bottom-left", "bottom-right"];

/** One quadrant of the sheet; the backend writes panel/view_id/position into its manifest. */
export interface LocationSheetPanel {
  panel?: number;
  position?: string | null;
  view_id?: string | null;
  repeated_padding?: boolean;
}
export interface LocationSheetPanelView {
  panel: number;
  position: LocationSheetPosition;
  view_id: string | null;
  repeated_padding: boolean;
}

export interface LocationImage {
  description?: string;
  editable?: LocationEditable;
  code: string;
  name: string;
  prompt: string;
  selected_prompt?: string | null;
  selected_media_settings?: Record<string, unknown> | null;
  exists: boolean;
  preview_url?: string | null;
  path?: string | null;
  media_settings?: Record<string, unknown> | null;
  current_settings_match?: boolean | null;
  error?: string | null;
  stale?: boolean;
  /** Set only for the single 2×2 sheet; legacy single images omit it entirely. */
  layout?: "2x2" | null;
  sheet_code?: string | null;
  /** Panels of the first sheet, order panel 1..4. Absent on legacy single images. */
  panels?: LocationSheetPanel[] | null;
  /** Only when the location has more than four accepted views (several sheets). */
  sheets?: { sheet_code?: string | null; panels?: LocationSheetPanel[] | null }[] | null;
  state?: LocationProgressState;
  progress?: { run_id?: string; state: LocationProgressState; error?: string | null; started_at?: string | null; completed_at?: string | null; updated_at?: string | null } | null;
}
export type LocationProgressState = "queued" | "running" | "ready" | "error";
export interface LocationsResponse {
  items: LocationImage[];
  total: number;
  ready: number;
  rendered?: number;
  selected_ready?: number;
  counts?: Record<LocationProgressState, number>;
  progress?: { run_id?: string; state: "running" | "ready" | "error" | "cancelled"; started_at?: string | null; completed_at?: string | null } | null;
}

export function locationSelectedReady(item: LocationImage): boolean {
  return item.exists && item.current_settings_match === true && !item.error && !item.progress?.error;
}
export function locationStateLabel(item: LocationImage): string {
  const state = item.progress?.state ?? item.state;
  if (state === "error" || item.error || item.progress?.error) return "Ошибка";
  if (state === "running") return "Генерируется";
  if (state === "queued") return "В очереди";
  if (locationSelectedReady(item)) return "Готово · текущие настройки";
  if (item.exists) return "Старое изображение";
  return "Ожидает генерации";
}
export function locationsSelectedReady(data?: LocationsResponse): number {
  return data?.selected_ready ?? data?.items.filter(locationSelectedReady).length ?? 0;
}
const SHEET_POSITIONS = new Set<string>(LOCATION_SHEET_POSITIONS);
function sheetPosition(value: unknown): LocationSheetPosition | null {
  return typeof value === "string" && SHEET_POSITIONS.has(value) ? value as LocationSheetPosition : null;
}
/** Sheet quadrants in canvas order; empty means a legacy single image, so nothing is labelled. */
export function locationSheetPanels(item: LocationImage): LocationSheetPanelView[] {
  const raw = item.panels ?? item.sheets?.[0]?.panels ?? [];
  const source = Array.isArray(raw) ? raw : [];
  const isSheet = item.layout === "2x2" || source.length > 0;
  if (!isSheet) return [];
  const byPosition = new Map<LocationSheetPosition, LocationSheetPanelView>();
  source.forEach((panel, index) => {
    const position = sheetPosition(panel.position) ?? LOCATION_SHEET_POSITIONS[index];
    if (!position || byPosition.has(position)) return;
    byPosition.set(position, {
      panel: typeof panel.panel === "number" && panel.panel > 0 ? panel.panel : index + 1,
      position,
      view_id: typeof panel.view_id === "string" && panel.view_id.trim() ? panel.view_id.trim() : null,
      repeated_padding: panel.repeated_padding === true,
    });
  });
  // A sheet marker without a complete mapping still labels all four quadrants.
  return LOCATION_SHEET_POSITIONS.map((position, index) => byPosition.get(position)
    ?? { panel: index + 1, position, view_id: null, repeated_padding: false });
}
/** A sheet keeps its panel mapping under a card that mirrors the 2×2 canvas. */
export function locationSheetLabel(panel: LocationSheetPanelView): string {
  return panel.view_id ? `${panel.position} · ${panel.view_id}` : panel.position;
}
/** Only canonical cards: one 2×2 sheet per location, never per-view background images. */
export const listLocations = (projectId: number) =>
  http<LocationsResponse>(`/api/projects/${projectId}/locations`);

const locationUrl = (projectId: number, code?: string) => `/api/projects/${projectId}/locations${code ? `/${encodeURIComponent(code)}` : ""}`;
export const addLocation = (projectId: number, fields: LocationEditable) =>
  http<{ item: LocationImage }>(locationUrl(projectId), { method: "POST", body: JSON.stringify(fields) });
export const saveLocation = (projectId: number, code: string, fields: Partial<LocationEditable>) =>
  http<{ item: LocationImage }>(locationUrl(projectId, code), { method: "PATCH", body: JSON.stringify(fields) });
export const regenerateLocation = (projectId: number, code: string) =>
  http<{ item: LocationImage }>(`${locationUrl(projectId, code)}/regenerate`, { method: "POST", body: "{}" }, 600_000);
export const uploadLocation = (projectId: number, code: string, file: File) => {
  const body = new FormData(); body.append("file", file);
  return http<{ item: LocationImage }>(`${locationUrl(projectId, code)}/image`, { method: "POST", body }, 90_000);
};
export const deleteLocation = (projectId: number, code: string) =>
  http<{ ok: boolean; code: string }>(locationUrl(projectId, code), { method: "DELETE" });
