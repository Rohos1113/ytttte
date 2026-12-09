"use client";

import type { ReactNode } from "react";
import { Badge } from "@/components/ui/badge";

/** Shared shell for image-frame and canonical-location results. */
export function MediaGalleryGrid({ children }: { children: ReactNode }) {
  return <div className="grid gap-3" style={{ gridTemplateColumns: "repeat(3, minmax(0, 1fr))" }}>{children}</div>;
}

export function MediaGalleryCard({ label, status, children }: {
  label: ReactNode;
  status?: ReactNode;
  children: ReactNode;
}) {
  return <div className="flex flex-col overflow-hidden rounded-xl border border-white/10 bg-black/40 backdrop-blur-md shadow-sm">
    <div className="flex items-center justify-between border-b border-white/10 bg-white/[0.02] px-2.5 py-1.5">
      <Badge variant="muted" className="font-mono text-[10px] text-cyan-300">{label}</Badge>
      <span className="text-[9px] text-muted-foreground">{status}</span>
    </div>
    {children}
  </div>;
}
