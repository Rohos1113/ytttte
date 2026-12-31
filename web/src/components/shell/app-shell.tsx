"use client";

import { Sparkles } from "lucide-react";
import { Topbar } from "./topbar";

export function AppShell({ children }: { children: React.ReactNode }) {
  return (
    <div className="app-shell flex h-screen h-dvh w-full max-w-full flex-col overflow-hidden bg-background text-foreground">
      {/* Topbar держит UiContext + модалки; children — sidebar/canvas/inspector */}
      <Topbar>{children}</Topbar>
    </div>
  );
}

export { Sparkles };
