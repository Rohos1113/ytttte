import type { MontageBoardUsedRef, MontageManualRef } from "./types.ts";

/** A still has its own ordered attachments, not the union of its scene. */
export function refsForImage(
  refs: MontageBoardUsedRef[],
  phase: "start" | "end",
): MontageBoardUsedRef[] {
  return refs
    .filter((ref) => {
      const index = ref[`${phase}_index`];
      if (typeof index === "number") return true;
      if (ref.phases) return ref.phases.includes(phase);
      return ref.start_index === undefined && ref.end_index === undefined;
    })
    .map((ref) => ({ ...ref, image_index: ref[`${phase}_index`] ?? ref.image_index }))
    .sort((a, b) => (a.image_index ?? Infinity) - (b.image_index ?? Infinity));
}

/** Cache versions and thumbnail routes do not change the attached file. */
export function refFileKey(url: string | null | undefined): string {
  if (!url) return "";
  const parsed = new URL(url, "http://localhost");
  return (parsed.searchParams.get("path") || `${parsed.origin}${parsed.pathname}`)
    .replaceAll("\\", "/").toLowerCase();
}

export function refIsHidden(ref: MontageBoardUsedRef, hidden: Set<string>): boolean {
  return hidden.has(ref.key.toLowerCase()) || Boolean(ref.code && hidden.has(ref.code.toLowerCase()));
}

export function attachedRefCount(
  used: MontageBoardUsedRef[],
  manual: MontageManualRef[],
  hidden: Set<string>,
): number {
  return new Set([
    ...used.filter((ref) => !refIsHidden(ref, hidden)).map((ref) => refFileKey(ref.image_url)),
    ...manual.map((ref) => refFileKey(ref.image_url)),
  ].filter(Boolean)).size;
}
