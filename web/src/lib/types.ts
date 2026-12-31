/**
 * Типы DTO с бэкенда. Шейп совпадает с app/web/schemas.py.
 */

export type ProjectStatus =
  | "new" | "planning" | "scripting" | "splitting"
  | "scene_designing" | "scene_agents_ready" | "scene_assembling" | "scene_design_ready"
  | "generating_hero" | "generating_items"
  | "enriching_1" | "enriching_2" | "enriching_3" | "enriching_4" | "enriching_5"
  | "generating_image_prompts" | "generating_images"
  | "generating_animation_prompts" | "generating_videos"
  | "generating_audio" | "generating_music" | "assembling" | "publishing"
  | "plan_ready" | "script_ready" | "frames_ready"
  | "hero_ready" | "items_ready"
  | "enrich_1_ready" | "enrich_2_ready" | "enrich_3_ready" | "enrich_4_ready" | "enrich_5_ready"
  | "image_prompts_ready" | "images_ready" | "animation_prompts_ready"
  | "videos_ready" | "audio_ready" | "music_ready"
  | "assembled" | "published" | "paused" | "failed";

export type NodeType =
  | "plan" | "script" | "split" | "scene_design" | "sd_agent" | "sd_assemble"
  | "hero" | "items" | "backgrounds"
  | "locations_light" | "images_light"
  | "enrich_1" | "enrich_2" | "enrich_3" | "enrich"
  | "image_prompts" | "images"
  | "animation_prompts" | "videos"
  | "audio" | "music" | "assemble" | "publish"
  | "hitl_gate" | "hitl_hero" | "hitl_images" | "hitl_videos" | "hitl_final"
  | "style_extract" | "hitl_style"
  | string; // допускаем кастомные типы

/** Один персонаж с листа «Персонажи» в project.xlsx. */
export interface ExcelHeroCharacter {
  id: string;
  name: string;
  look: string;
  clothes: string;
  char: string;
  rules: string;
  size?: string;
  ref_ids: string[];
  prompt_name: string | null;
}

export type NodeRunStatus =
  | "pending" | "queued" | "running" | "waiting_hitl"
  | "done" | "failed" | "skipped";

export type WorkflowRunStatus =
  | "new" | "running" | "paused" | "waiting_hitl"
  | "done" | "failed" | "cancelled";

export interface WorkflowNode {
  id: string;
  type: NodeType;
  position: { x: number; y: number };
  data: Record<string, unknown> & { label?: string; description?: string };
}

/** after=связь (+вход решает приёмник), gate/pass=ок, fail=не ок; feed/review — legacy */
export type WorkflowEdgeKind =
  | "after"
  | "feed"
  | "review"
  | "gate"
  | "pass"
  | "fail";

export interface WorkflowEdge {
  id: string;
  source: string;
  target: string;
  sourceHandle?: string | null;
  targetHandle?: string | null;
  label?: string | null;
  data?: {
    kind?: WorkflowEdgeKind;
    [key: string]: unknown;
  } | null;
}

export interface WorkflowSummary {
  id: number;
  name: string;
  description: string | null;
  version: number;
  is_default: boolean;
  created_at: string;
  updated_at: string;
}

export interface WorkflowDetail extends WorkflowSummary {
  nodes: WorkflowNode[];
  edges: WorkflowEdge[];
  meta: Record<string, unknown>;
}

/** Механика, для которой применима группа: v1 / v2 / обе. */
export type GroupPipelineMode = "v1" | "v2" | "both";

/** Группа нод (пресет канваса) из GET /api/node-groups. */
export interface NodeGroupSummary {
  id: string;
  title: string;
  description: string;
  category: string;
  /** Для какой механики группа: v1, v2 или both. */
  pipeline_mode?: GroupPipelineMode;
  node_count: number;
  nodes: { key: string; label: string; type: string }[];
  default_after_type: string;
  /** Встроенная (из кода) — true; пользовательская (node_groups/*.json) — false. */
  builtin: boolean;
  /** ISO-время последнего обновления (у пользовательских). */
  updated_at?: string | null;
}

/** Полный spec группы из GET /api/node-groups/{id} — для превью дизайна. */
export interface NodeGroupDetail {
  id: string;
  title: string;
  description: string;
  category: string;
  /** Для какой механики группа: v1, v2 или both. */
  pipeline_mode?: GroupPipelineMode;
  builtin: boolean;
  updated_at?: string | null;
  default_after_type: string;
  entry_keys: string[];
  exit_key: string;
  exit_edge_kind: string;
  project_meta: Record<string, unknown>;
  nodes: {
    key: string;
    label: string;
    type: string;
    description: string;
    dx: number;
    dy: number;
    marker: string | null;
    prompt_variant: string | null;
    slot_overflow: boolean;
    has_operator_config: boolean;
  }[];
  internal_edges: { source: string; target: string; kind: string }[];
}

export type PipelineMode = "v1" | "v2";

export interface ProjectSummary {
  id: number;
  slug: string;
  title?: string | null;
  topic: string;
  status: ProjectStatus;
  hero_mode: string;
  auto_mode: boolean;
  pipeline_mode?: PipelineMode;
  created_at: string;
  updated_at: string;
  mass_parent_id?: number | null;
  mass_factory?: boolean;
  mass_lane_position?: number | null;
  sidebar_folder_id?: string | null;
  sidebar_order?: number | null;
  gen_queue_position?: number | null;
  tenant_id?: string | null;
}

export interface SidebarFolder {
  id: string;
  name: string;
  order: number;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface GenQueueIdleInfo {
  project_id: number;
  position: number;
  reason: string;
  detail: string;
}

export interface SidebarLayout {
  folders: SidebarFolder[];
  project_layout: Record<string, { folder_id: string | null; order: number }>;
  gen_queue: number[];
  gen_queue_positions: Record<number, number>;
  gen_queue_idle?: GenQueueIdleInfo | null;
}

export interface GenerationConfigPresetSettings {
  image_generator?: string | null;
  aspect_ratio?: string | null;
  image_resolution?: string | null;
  image_quality?: string | null;
  image_relax?: boolean | null;
  video_generator?: string | null;
  video_resolution?: string | null;
  video_relax?: boolean | null;
}

export interface GenerationConfigPreset {
  id: string;
  name: string;
  settings: GenerationConfigPresetSettings;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface ProjectDetail extends ProjectSummary {
  general_plan: string | null;
  script_text: string | null;
  hero_description: string | null;
  image_generator: string | null;
  aspect_ratio: string | null;
  image_resolution: string | null;
  image_quality: string | null;
  image_relax: boolean | null;
  video_generator: string | null;
  video_resolution: string | null;
  video_relax: boolean | null;
  hero_count: number | null;
  hero_descriptions: string[];
  hero_variations: number[];
  hero_variation_modifiers: unknown[];
  item_descriptions: string[];
  item_variations: number[];
  enrich_slots_count: number;
  prompt_overrides: Record<string, unknown>;
  gpt_text_overrides: Record<string, string>;
  meta: Record<string, unknown>;
  montage_handoff_pending?: boolean;
  /** Воркер держит asyncio-task (даже если status уже откатили). */
  generation_active?: boolean;
}

export interface NodeRunDTO {
  id: number;
  workflow_run_id: number;
  node_key: string;
  node_type: NodeType;
  status: NodeRunStatus;
  progress: number;
  progress_text: string | null;
  error: string | null;
  hitl_request_id: number | null;
  attempts: number;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string;
  meta?: Record<string, unknown>;
}

export interface WorkflowRunSummary {
  id: number;
  workflow_id: number;
  project_id: number;
  status: WorkflowRunStatus;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkflowRunDetail extends WorkflowRunSummary {
  nodes_snapshot: WorkflowNode[];
  edges_snapshot: WorkflowEdge[];
  node_runs: NodeRunDTO[];
}

export interface FrameDTO {
  id: number;
  project_id: number;
  number: number;
  voiceover_text: string;
  meaning: string | null;
  transition_from: string | null;
  transition_to: string | null;
  duration_seconds: number | null;
  start_ts: number | null;
  end_ts: number | null;
  image_prompt: string | null;
  animation_prompt: string | null;
  status: string;
  attrs: Record<string, unknown>;
}

export interface MontageBoardCharacterRef {
  id: string;
  /** Код рефа в проекте: c02 / i01. */
  code?: string;
  /** Кто это: имя персонажа или предмета. */
  name: string;
  image_url: string | null;
}

export interface MontageBoardParentRef {
  number: number;
  label: string;
  image_url: string | null;
}

/** Реф, реально указанный в Image 1…N промта кадра. */
export interface MontageBoardUsedRef {
  key: string;
  kind: string;
  code?: string;
  name: string;
  image_url?: string | null;
  description?: string;
  image_index?: number | null;
  start_index?: number | null;
  end_index?: number | null;
  phases?: string[];
  /** Где именно используется: шот и номер Image в START/END. */
  usages?: {
    shot_id: string;
    start_index?: number | null;
    end_index?: number | null;
  }[];
}

/** Фон кадра: код локации (`f01`) и картинка `backgrounds/f01.png`. */
export interface MontageBoardBackgroundRef {
  id: string;
  code: string;
  name: string;
  image_url: string | null;
}

/** Реф, приложенный кадру на доске: вид + имя, видное в монтаже. */
export interface MontageManualRef {
  id: string;
  kind: string;
  kind_label: string;
  name: string;
  /** Готовый реф проекта: при отвязке файл остаётся на месте. */
  linked?: boolean;
  image_url: string | null;
}

/** Готовый реф проекта (`characters/`, `items/`) для окна «приложить». */
export interface MontageRefAsset {
  kind: string;
  kind_label: string;
  code: string;
  name: string;
  file: string;
  image_url: string | null;
}

/** Виды рефов для загрузки нового (id + подпись). */
export interface MontageRefKindChoice {
  id: string;
  label: string;
}

export interface MontageAnchorRow {
  "якорь": string;
  "изменение"?: string;
  "главный"?: boolean;
  found?: boolean;
  cell_index?: number | null;
  frame_number?: number | null;
}

export interface MontageSceneChainRow {
  n: number;
  place?: string;
  action?: string;
  vo?: string;
}

/** Отчёт «Улучшить сцену»: ячейка прошла 3 ноды группы script_frames_qc. */
export interface MontageImproveReport {
  nodes: { node: string; label: string; status: string; note: string }[];
  budget?: number;
  anchors?: { n: number; "якорь": string; "закадр": string; "бюджет"?: number }[];
  shots: {
    "порядок"?: number;
    "якорь_n"?: number;
    "зона"?: string;
    "роль"?: string;
    "действие"?: string;
    "объект"?: string;
    "план"?: string;
    "ракурс"?: string;
    "движение"?: string;
    "стык"?: string;
    "закадр"?: string;
  }[];
  passport?: Record<string, string>;
  passport_changed?: string[];
  warnings?: string[];
}

export interface MontageBoardShot {
  /** ID шота из attrs кадра: S1-K1, S22-K3. */
  id: string;
  parent_id?: string | null;
  порядок?: number | null;
  номер?: number | null;
  сцена?: number | null;
  действие: string;
  фон?: string;
  фон_код?: string;
  кто?: string;
  где?: string;
  место?: string;
  план?: string;
  позы?: string;
  старт?: string | number | null;
  конец?: string | number | null;
  длительность?: number | null;
  закадр?: string;
  /** Still шота: images/<Sx-Ky>.png, пока файла нет — null. */
  image_url?: string | null;
  /** END-кадр шота: images/<Sx-Ky>-END.png, пока файла нет — null. */
  end_image_url?: string | null;
  /** Промт картинки шота из attrs["кадры"] — читается под кадром. */
  промт_картинки?: string;
  /** END-промт доступен и до генерации / после удаления END PNG. */
  промт_картинки_конец?: string;
  character_refs?: MontageBoardCharacterRef[];
  item_refs?: MontageBoardCharacterRef[];
  background_ref?: MontageBoardBackgroundRef | null;
  used_refs?: MontageBoardUsedRef[];
}

export interface MontageBoardFrame {
  frame_id: number;
  number: number;
  /** Помечен корзиной. Строка кадра на месте, лента его показывает. */
  удалён?: boolean;
  активен?: boolean;
  voiceover_text: string;
  voiceover_excel: string;
  characters: string;
  character_refs: MontageBoardCharacterRef[];
  /** Фон кадра: код локации (`f01`) и картинка `backgrounds/f01.png`. */
  background_ref?: MontageBoardBackgroundRef | null;
  /** Still VO-родителя ячейки — реф покрытия для всех шотов группы. */
  ref_parent?: MontageBoardParentRef | null;
  /** Персонажи всей VO-ячейки, не только этой колонки. */
  group_character_refs?: MontageBoardCharacterRef[];
  item_refs?: MontageBoardCharacterRef[];
  /** Рефы кадра, добавленные вручную с доски. */
  manual_refs?: MontageManualRef[];
  /** Коды рефов, снятых чекбоксом в окне референсов (обратимо). */
  hidden_refs?: string[];
  start_ts: number | null;
  end_ts: number | null;
  duration_seconds: number | null;
  has_shot2: boolean;
  /** Freeze СТАРТ/КОНЕЦ: колонка конечного still, даже без PNG. */
  has_end_still?: boolean;
  /** В кадре есть текст раскладки — иначе конечный кадр не угадываем. */
  has_layout?: boolean;
  layout_start?: string;
  layout_end?: string;
  shot1_use_seconds: number | null;
  shot2_use_seconds: number | null;
  shot1_timeline_start: number | null;
  shot1_timeline_end: number | null;
  shot2_timeline_start: number | null;
  shot2_timeline_end: number | null;
  video_shot1_duration: number | null;
  video_shot2_duration: number | null;
  image_shot1_url: string | null;
  image_shot2_url: string | null;
  /** Отдельный still общего плана, не исходный shot1. */
  image_parent_url?: string | null;
  video_shot1_url: string | null;
  video_shot2_url: string | null;
  /** Промт исходного изображения / видео (Excel → Frame), для модалки редактирования. */
  image_prompt_shot1?: string;
  image_prompt_shot2?: string;
  animation_prompt_shot1?: string;
  animation_prompt_shot2?: string;
  plan_column: number;
  /** Покрытие script_frames_qc: крупность / действие / родитель-дочерний. */
  shot_plan?: string;
  shot_action?: string;
  shot_kind?: "parent" | "child" | "";
  shot_parent_number?: number | null;
  shot_parent_id?: string;
  /** Формат сцены: шаблон T0…T10 / X1 / X2. */
  shot_template?: string;
  /** Сколько якорей принадлежит ЭТОМУ кадру. */
  shot_anchors?: number;
  /** Якорь закадра этого кадра (не всей ячейки). */
  shot_anchor?: string;
  /** «было → стало» первого якоря кадра. */
  shot_anchor_change?: string;
  shot_anchor_main?: boolean;
  /** Якорь найден в закадре этого кадра (иначе строка красная). */
  shot_anchor_found?: boolean;
  /** Якоря ЭТОГО кадра — правятся строкой «Якорь» на доске. */
  shot_anchor_rows?: MontageAnchorRow[];
  /** У ячейки один кадр — якоря можно добавлять / удалять. */
  anchor_can_add?: boolean;
  /** Все биты VO-ячейки: нужны, чтобы правка одного шота не стёрла соседей. */
  scene_anchor_rows?: MontageAnchorRow[];
  /** Полный закадр VO-ячейки (сцены). */
  vo_cell_full?: string;
  /** Сохранённый кусок закадра — полный текст сцены при перегенерации. */
  vo_span?: { start: number; end: number; text: string } | null;
  /** Неиспользованный закадр до этой сцены (общий с «после» предыдущей). */
  vo_unused_before?: string;
  /** Неиспользованный закадр после этой сцены (общий с «до» следующей). */
  vo_unused_after?: string;
  /** Куски закадра ячейки, пропущенные между кадрами. */
  vo_unused_between?: string[];
  /** Номер последнего живого кадра с закадром до обрыва. */
  vo_unused_after_number?: number | null;
  shot_angle?: string;
  shot_move?: string;
  shot_stitch?: string;
  shot_stitch_label?: string;
  scene_place?: string;
  scene_set?: string;
  scene_characters?: string;
  scene_lighting?: string;
  scene_id?: string;
  scene_no?: string;
  scene_props?: string;
  scene_accent?: string;
  scene_bg?: string;
  scene_sense?: string;
  scene_visual_type?: string;
  scene_feature?: string;
  /** Что предлагает дерево «Выбор» для формата сцены. */
  scene_template_auto?: string;
  /** Последовательность кадров сцены (действие → действие) — на всю VO-ячейку. */
  scene_action?: string;
  /** Нумерованные сцены ``N.`` внутри VO-ячейки (куски для пересборки). */
  scene_chain?: MontageSceneChainRow[];
  /** Номер VO-родителя ячейки (сцена). Не coverage_parent_id / X1. */
  vo_scene_number?: number | null;
  vo_scene_size?: number;
  /** leftover-клей (не живой шот). Живых детей не режем по scene_chain.length. */
  shot_leftover?: boolean;
  /** Запланированные шоты кадра из attrs["кадры"]: колонка на каждый. */
  planned_shots?: MontageBoardShot[];
  /** Все фактические рефы START/END-промтов шотов кадра. */
  used_refs?: MontageBoardUsedRef[];
}

export interface MontageBoardMeta {
  video_trims: Record<string, { start: number; end: number }>;
  stale_videos: string[];
  highlights: string[];
  /** Слоты с ошибкой последнего apply (красная подсветка). */
  failed_highlights?: string[];
  corrections: Record<string, string>;
  pending_ops?: Array<{
    type: string;
    frame_number: number;
    shot?: number;
    prompt?: string;
    correction?: string;
    plan?: string;
    action?: string;
    kind?: string;
    parent_number?: number;
  }>;
  applied_at: string | null;
}

export interface MontageBoardDTO {
  frames: MontageBoardFrame[];
  frame_count: number;
  /** Всего запланированных шотов (сумма planned_shots по кадрам). */
  shots_total?: number;
  /** Ширина доски в колонках: подпись строки + по колонке на шот. */
  board_columns?: number;
  meta: MontageBoardMeta;
  /** Формат кадра проекта («9:16», «16:9», …) для картинки на доске. */
  frame_aspect?: string | null;
  /** Строки План / Действие / Кадр — только если на канвасе script_frames_qc. */
  show_coverage_rows?: boolean;
  coverage_plan_choices?: string[];
  coverage_angle_choices?: string[];
  coverage_move_choices?: string[];
  coverage_light_choices?: string[];
  coverage_visual_type_choices?: string[];
  coverage_stitch_choices?: Array<{ id: string; label: string }>;
  coverage_template_choices?: MontageTemplateChoice[];
  ref_kind_choices?: MontageRefKindChoice[];
}

// ---- Проверка картинок монтажа (docs/MONTAGE-IMAGE-CHECK.md §10) ----

/** Настройки механики проверки (meta.montage_board.image_check_settings). */
export interface MontageCheckSettings {
  kind: "images" | "video";
  mode: "notify" | "auto";
  /** id варианта промта из prompts/check_montage/<id>.md. */
  agent: string;
  /** Свободная задача проверки (пусто — только промт варианта). */
  task: string;
  /** 0..5 — сколько раз перепроверять кадр после регена. */
  max_rechecks: number;
  /** 0..5 — сколько раз перегенерировать кадр за прогон. */
  max_regens: number;
  frames_per_sheet: number;
  sheet_long_side: number;
}

/** Агент проверки: вариант промта с заголовком и кратким описанием. */
export interface MontageCheckAgent {
  id: string;
  title: string;
  summary: string;
}

/** Вердикт проверки по одному кадру проекта. */
export interface MontageCheckFrameResult {
  frame_number: number;
  verdict: "pass" | "fail" | "skip";
  score: number | null;
  prompt_match: boolean;
  problems: string[];
  sheet: string | null;
  cell: number | null;
  checked_at: string | null;
  regen_round: number;
}

/** Версия картинки кадра в истории (активная или архивная). */
export interface MontageCheckHistoryItem {
  frame_number: number;
  shot: number;
  file: string;
  path: string;
  url: string | null;
  created_at: string | null;
  source: "generated" | "regen" | "archive";
  verdict: "pass" | "fail" | "unknown";
  problems: string[];
  active: boolean;
}

/** Фоновая джоба проверки картинок. */
export interface MontageCheckJob {
  status: "idle" | "running" | "done" | "error" | "cancelled";
  phase?: string;
  phase_detail?: string;
  done?: number;
  total?: number;
  error?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  result?: Record<string, unknown> | null;
}

/** Ответ `GET /api/projects/{id}/montage-board/check`. */
export interface MontageCheckDTO {
  settings: MontageCheckSettings;
  agents: MontageCheckAgent[];
  job: MontageCheckJob;
  frames: MontageCheckFrameResult[];
  history: MontageCheckHistoryItem[];
  summary: { total: number; pass: number; fail: number; skip: number };
}


/** Нода, у которой есть проверка вердиктов по карточкам. */
export type NodeCheckScope = "locations" | "heroes" | "backgrounds" | "frames" | "items";

/** Фоновая джоба проверки карточек ноды. */
export interface NodeCheckJob {
  status: "idle" | "running" | "done" | "error" | "cancelled";
  started_at?: string | null;
  finished_at?: string | null;
  error?: string | null;
  units_total?: number;
  units_done?: number;
  /** Номер текущего цикла «проверка → регенерация», 1..cycle_of. */
  cycle?: number | null;
  /** Сколько всего циклов за прогон (settings.max_cycles). */
  cycle_of?: number | null;
}

/** Картинка карточки (лист или панель листа) вместе с подписью. */
export interface NodeCheckImage {
  url: string | null;
  /** Подпись: вид, ракурс, панель листа. */
  role?: string | null;
}

/** Один цикл проверки карточки — история перепроверок после регенерации. */
export interface NodeCheckCycleItem {
  cycle?: number | null;
  verdict?: "pass" | "fail" | null;
  score?: number | null;
  problems?: string[];
  regen_prompt?: string | null;
  checked_at?: string | null;
  image_url?: string | null;
  missing?: boolean;
}

export interface NodeCheckMechanicScore {
  id: string;
  score: number;
  reason: string;
}

export interface NodeCheckVariant {
  id: string;
  image_url: string | null;
  path: string | null;
  score_percent: number | null;
  verdict: "pass" | "fail" | null;
  mechanic_scores: NodeCheckMechanicScore[];
  cycle: number | null;
  selected: boolean;
  best: boolean;
}

/** Вердикт проверки одной карточки (локация, персонаж, фон). */
export interface NodeCheckUnit {
  key: string;
  title: string;
  image_url: string | null;
  /** Все картинки карточки; старые ответы бэкенда поля не отдают. */
  images?: NodeCheckImage[];
  verdict: "pass" | "fail" | null;
  score: number | null;
  prompt_match: boolean | null;
  problems: string[];
  regen_prompt: string | null;
  checked_at: string | null;
  missing: boolean;
  /** История циклов проверки карточки (если бэкенд отдаёт). */
  history?: NodeCheckCycleItem[];
  /** Номер последнего цикла и след перегенерации (новые поля сервиса). */
  cycle?: number | null;
  regen_round?: number | null;
  regen_prompt_used?: string | null;
  score_percent?: number | null;
  mechanic_scores?: NodeCheckMechanicScore[];
  variants?: NodeCheckVariant[];
  selected_variant_id?: string | null;
  recommended_variant_id?: string | null;
  best_variant_id?: string | null;
  needs_variant_approval?: boolean;
}

/** Настройки проверки карточек ноды (GET/POST .../settings). */
export interface NodeCheckSettings {
  /** notify — только вердикты; auto — перегенерация с повторной проверкой. */
  mode?: "notify" | "auto";
  /** true — проверять каждое поступившее изображение без нажатия кнопки. */
  auto_check?: boolean;
  /** 1..5 — сколько циклов «проверка → регенерация» делать за прогон. */
  max_cycles?: number;
  /** id варианта агента проверки. */
  agent?: string | null;
  /** Переключатели механик: id → включена ли (пусто = включены все). */
  mechanics?: Record<string, boolean> | null;
  /** Реакция на ошибку по механике: id → critical / attention / ignore. */
  severity?: Record<string, NodeCheckSeverity> | null;
  /** Минимальная оценка каждой включённой механики, 0..100; по умолчанию 80. */
  thresholds?: Record<string, number> | null;
  best_variant_mode?: "auto" | "confirm";
  /** Отредактированные тексты правил: id → текст (перекрывает дефолт). */
  rule_texts?: Record<string, string> | null;
  /** Свои правила, добавленные вручную. */
  custom_mechanics?: NodeCheckCustomMechanic[] | null;
}

/** Своё правило проверки, добавленное владельцем. */
export interface NodeCheckCustomMechanic {
  id?: string;
  title: string;
  rule: string;
  severity?: NodeCheckSeverity;
  threshold?: number;
}

/** Три варианта реагирования на ошибку: красное, жёлтое, белое. */
export type NodeCheckSeverity = "critical" | "attention" | "ignore";

/** Одна механика проверки: реальный текст правила и реакция на ошибку. */
export interface NodeCheckMechanic {
  id: string;
  /** Кусок промта, к которому привязано правило (check / pair / panel / …). */
  group: string;
  group_title: string;
  title: string;
  hint: string;
  /** Реальный текст проверки — то, что уходит агенту. */
  rule: string;
  threshold: number;
  severity?: NodeCheckSeverity;
  severity_title?: string;
  enabled: boolean;
  /** Текст правила правил человек (а не дефолт). */
  edited: boolean;
  /** Своё правило владельца (можно удалить). */
  custom: boolean;
}

/** Ответ `GET /api/projects/{id}/node-check/{scope}/prompt`: правила проверки. */
export interface NodeCheckPromptResponse {
  scope: NodeCheckScope;
  agent: string;
  /** Готовый промт: правила включённых механик уже подставлены. */
  text: string;
  /** Шаблон с {{MECHANICS}} — его и правим, правила подставляются при сборке. */
  template?: string;
}

/** Ответ `GET/POST /api/projects/{id}/node-check/{scope}/settings`. */
export interface NodeCheckSettingsResponse {
  settings: NodeCheckSettings;
}

/** Ответ `GET /api/projects/{id}/node-check/{scope}`. */
export interface NodeCheckResponse {
  scope: NodeCheckScope;
  agents: string[];
  /** Настройки проверки; бэкенд может отдавать их только в /settings. */
  settings?: NodeCheckSettings;
  job: NodeCheckJob;
  units: NodeCheckUnit[];
  summary: string | null;
  checked_at: string | null;
  model: string | null;
  /** Механики проверки списком (что оцениваем и что выключено). */
  mechanics?: NodeCheckMechanic[];
}

/** Паспорт загрузки, с которым версия попала в историю. */
export interface NodeCheckHistoryUpload {
  upload_original_filename?: string | null;
  upload_content_type?: string | null;
  upload_id?: string | null;
  request_id?: string | null;
  uploaded_at?: string | null;
  uploaded_by?: string | null;
  upload_original_sha256?: string | null;
  image_sha256?: string | null;
  [key: string]: unknown;
}

/** Референс из истории версий ноды: артефакт или архивная копия файла. */
export interface NodeCheckHistoryItem {
  unit_key: string;
  code: string;
  kind?: string | null;
  path?: string | null;
  /** Превью для сетки (`/api/files?...&thumb=1`). */
  url: string;
  /** Полный размер для просмотра крупно. */
  full_url?: string | null;
  /** Ссылка на скачивание (сервер отдаёт Content-Disposition: attachment). */
  download_url?: string | null;
  created_at?: string | null;
  size?: number | null;
  exists?: boolean;
  prompt_chars?: number | null;
  /** Первые ~600 символов промта, которым рисовали. */
  prompt?: string | null;
  verdict?: "pass" | "fail" | null;
  score?: number | null;
  checked_at?: string | null;
  /** Старая версия из <каталог>/history — уже не активна. */
  archived?: boolean;
  /** Откуда версия: upload, generation, node_check, legacy и т. п. */
  source?: string | null;
  /** Паспорт загрузки: имя файла, request/upload id, время и автор. */
  upload?: NodeCheckHistoryUpload | null;
  /** Эта версия сейчас показана в ноде. */
  active?: boolean;
  /** Версию можно сделать текущей. */
  selectable?: boolean;
  /** SHA-256 содержимого файла. */
  image_sha256?: string | null;
  archived_reason?: string | null;
  original_path?: string | null;
  history_path?: string | null;
  variant_id?: string | null;
  artifact_id?: number | null;
}

/** Ответ `GET /api/projects/{id}/node-check/{scope}/history`. */
export interface NodeCheckHistoryResponse {
  scope: NodeCheckScope;
  /** Фильтр, с которым запрашивали (пусто — все единицы). */
  unit_key?: string | null;
  total: number;
  offset?: number;
  limit?: number;
  items: NodeCheckHistoryItem[];
}


/** Вид переменной — управляет тем, как панель её рисует. */
export type MontageVariableKind =
  | "text"
  | "longtext"
  | "list"
  | "frames"
  | "image"
  | "video"
  | "audio"
  | "json"
  | "number"
  | "bool";

/** Элемент списка: подпись, а у файлов ещё и ссылка на `/api/files` / артефакт. */
export interface MontageVariableItem {
  label: string;
  url?: string;
}

/** Строка таблицы «кадр → значение» (`kind === "frames"`). */
export interface MontageVariableFrameRow {
  frame: number;
  value: string;
}

/**
 * Одна переменная ноды. Значения собирает бэкенд
 * (`GET /api/projects/{id}/montage/variables`) — фронт ничего не хардкодит.
 */
export interface MontageVariable {
  key: string;
  label: string;
  kind: MontageVariableKind;
  /** Откуда значение: `projects.general_plan`, `frames.image_prompt`, `disk:scenes`… */
  source: string;
  value:
    | string
    | number
    | boolean
    | null
    | Array<string | MontageVariableItem | MontageVariableFrameRow>
    | Record<string, unknown>;
  /** Первые ~300 символов — то, что видно в свёрнутом виде. */
  preview: string;
  /** Длина текста в символах, число элементов списка / строк / файлов. */
  count: number;
  /** Текст длиннее лимита: полного `value` нет, только preview. */
  truncated?: boolean;
  /** Переменная не собралась — показываем причину, а не пустоту. */
  error?: string;
}

/** Состояние ноды в терминах панели (failed → error, skipped → disabled). */
export type MontageVariableNodeState = "done" | "running" | "pending" | "error" | "disabled";

export interface MontageVariableNode {
  node_key: string;
  node_type: string;
  label: string;
  step_code: string | null;
  state: MontageVariableNodeState;
  /** Строки доски, которые питает шаг (`image1`, `video1`, `voiceover`, …). */
  montage_rows: string[];
  vars: MontageVariable[];
}

export interface MontageVariablesTotals {
  frames: number;
  images: number;
  videos: number;
  heroes: number;
  backgrounds: number;
}

/** Ответ `GET /api/projects/{id}/montage/variables` — переменные по нодам графа. */
export interface MontageVariablesDTO {
  project_id: number;
  slug: string;
  status: string;
  generated_at: string;
  frames_total: number;
  nodes: MontageVariableNode[];
  totals: MontageVariablesTotals;
}

/** Формат сцены из каталога `templates/shot_templates/shot_templates.json`. */
export interface MontageTemplateChoice {
  id: string;
  name: string;
  when: string;
  axis?: string;
  ladder?: string;
  example?: string;
  shots?: number;
  required?: number;
  plans: string[];
  roles: string[];
}

export interface PromptDTO {
  id: number;
  key: string;
  version: number;
  text: string;
  active: boolean;
  created_at: string;
}

export type HITLKind =
  | "approve_plan" | "approve_script" | "approve_hero"
  | "approve_images" | "approve_videos" | "approve_final";

export type HITLDecisionValue =
  | "pending" | "approved" | "regenerate" | "edit_prompt" | "rejected";

export interface HITLDTO {
  id: number;
  project_id: number;
  frame_id: number | null;
  kind: HITLKind;
  decision: HITLDecisionValue;
  payload: Record<string, unknown>;
  decided_at: string | null;
  created_at: string;
}

export interface ArtifactDTO {
  id: number;
  project_id: number;
  frame_id: number | null;
  kind: string;
  uuid: string;
  path: string;
  meta: Record<string, unknown>;
  created_at: string;
}

export interface FleetTransferState {
  project_id: number;
  job?: string;
  phase: string;
  direction?: string;
  percent?: number;
  sent_mb?: number;
  total_mb?: number;
  message?: string;
  source_node?: string;
  target?: string;
  slug?: string;
  status: "active" | "done" | "error";
}

/**
 * Шейп событий из WebSocket (publish_node_event / publish_project_event / ...).
 */
export type BusEvent =
  | { type: "subscribed"; channel: string }
  | { type: "node_status_changed"; run_id: number; node_key: string; node_type: string; from: NodeRunStatus; to: NodeRunStatus; project_id?: number; error?: string | null }
  | { type: "run_created"; run_id: number; project_id: number; workflow_id: number }
  | { type: "run_cancelled"; run_id: number }
  | { type: "project_created"; project_id: number; slug: string; topic: string }
  | { type: "project_updated"; project_id: number }
  | { type: "project_deleted"; project_id: number }
  | { type: "hitl_pending"; project_id: number; hitl_id: number; kind: string }
  | { type: "hitl_decided"; project_id: number; hitl_id: number; decision: string; kind: string }
  | { type: "log"; run_id: number; level: string; line: string }
  | (Record<string, unknown> & { type: string });

/** Панель ноды «Озвучка»: голос и утверждение для персонажа. */
export interface VoiceCastSpeaker {
  code: string;
  name: string;
  look: string;
  lines_count: number;
  emotions: string[];
  voice_id: string;
  voice_name: string;
  approved: boolean;
  sample_url: string;
  image_url: string;
}

/** Реплика сцены для панели озвучки. */
export interface VoiceCastLine {
  frame_number: number;
  order: number;
  speaker: string;
  text: string;
  emotion: string;
}

/** Ответ GET/PUT /api/projects/{id}/voice-cast. */
export interface VoiceCastPayload {
  project_id: number;
  frames_total: number;
  frames_with_speech: number;
  lines_total: number;
  speakers: VoiceCastSpeaker[];
  status: { total: number; approved: number; missing: string[]; unapproved: string[]; ready: boolean };
  lines: VoiceCastLine[];
  applied?: number;
}
