/** Маппинг типа ноды на код шага пайплайна (как в Telegram-меню). */

export const NODE_TO_STEP: Record<string, string> = {
  plan: "plan",
  script: "script",
  split: "split",
  scene_design: "scene_d",
  sd_agent: "scene_d",
  sd_assemble: "scene_asm",
  hero: "hero",
  items: "items",
  locations: "loc",
  // Metadata/UI only: the run button of these canvas-only nodes is intercepted
  // in StudioWorkspace and goes to their own runner. Base steps stay untouched.
  locations_light: "loc",
  images_light: "img",
  backgrounds: "bg",
  excel_gpt: "excel_gpt",
  image_prompts: "img_pr",
  images: "img",
  animation_prompts: "anim_pr",
  videos: "video",
  music: "music",
  audio: "audio",
  sfx_plan: "sfx_plan",
  sfx_gen: "sfx_gen",
  assemble: "assemble",
  publish: "publish",
};

/** Шаги с папкой prompts/* (legacy .md варианты в Node Studio). */
export const STEPS_WITH_PROMPT_VARIANTS = new Set([
  "plan",
  "script",
  "split",
  "hero",
  "hero_style",
  "items",
  "excel_gpt",
  "enrich_1",
  "enrich_2",
  "enrich_3",
  "enrich_4",
  "enrich_5",
  "img_pr",
  "anim_pr",
  "music",
]);

export function stepCodeForNodeType(nodeType: string): string | undefined {
  if (nodeType.startsWith("hitl_")) return undefined;
  if (nodeType.startsWith("enrich_")) return "excel_gpt";
  return NODE_TO_STEP[nodeType];
}

export function stepHasPromptVariants(stepCode: string | undefined): boolean {
  return !!stepCode && STEPS_WITH_PROMPT_VARIANTS.has(stepCode);
}
