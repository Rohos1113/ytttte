import assert from "node:assert/strict";
import { test } from "node:test";

import {
  PLAN_CINEMA_PROMPT_STEP,
  isPlanCinemaCodeOnlyKind,
  planCinemaKindFromNodeKey,
  planCinemaPromptStepFor,
} from "./plan-cinema-nodes.ts";

test("ноды группы plan_cinema узнаются по ключу", () => {
  assert.equal(planCinemaKindFromNodeKey("n_excel_gpt_pk_shots"), "shots");
  assert.equal(planCinemaKindFromNodeKey("n_excel_gpt_pk_prompts"), "prompts");
  assert.equal(planCinemaKindFromNodeKey("n_excel_gpt_pk_scenes"), "scenes");
  assert.equal(planCinemaKindFromNodeKey("n_excel_gpt_1795037706106"), null);
  assert.equal(planCinemaKindFromNodeKey("n_images"), null);
  assert.equal(planCinemaKindFromNodeKey(null), null);
});

test("панель промтов у нод группы открывает папку группы", () => {
  assert.equal(planCinemaPromptStepFor("n_excel_gpt_pk_shots"), PLAN_CINEMA_PROMPT_STEP);
  assert.equal(PLAN_CINEMA_PROMPT_STEP, "group:plan_cinema");
});

test("камера открывает редактируемый промт группы, а не чужой default", () => {
  assert.equal(planCinemaKindFromNodeKey("n_excel_gpt_pk_camera"), "camera");
  assert.equal(isPlanCinemaCodeOnlyKind("camera"), false);
  assert.equal(planCinemaPromptStepFor("n_excel_gpt_pk_camera"), "group:plan_cinema");
  assert.equal(planCinemaKindFromNodeKey("n_excel_gpt_pk_camera_other"), null);
});

test("ноды-код стиля и отчёта мастер-промта не имеют", () => {
  assert.equal(isPlanCinemaCodeOnlyKind("style"), true);
  assert.equal(isPlanCinemaCodeOnlyKind("report"), true);
  assert.equal(isPlanCinemaCodeOnlyKind("shots"), false);
  assert.equal(planCinemaPromptStepFor("n_excel_gpt_pk_style"), null);
  assert.equal(planCinemaPromptStepFor("n_excel_gpt_pk_report"), null);
});
