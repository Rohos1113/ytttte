/** A locations result must never pick legacy 2×2 backgrounds or per-view sheets. */
export function isCanonicalLocationArtifact(artifact: {
  kind: string;
  meta?: Record<string, unknown> | null;
}): boolean {
  return artifact.kind === "location_reference" && artifact.meta?.archived !== true;
}
