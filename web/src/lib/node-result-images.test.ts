import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import test from "node:test";

// Exercise the real resolver in Node without loading the browser API and UI modules.
const hooks = registerHooks({
  resolve(specifier, context, nextResolve) {
    const stubs: Record<string, string> = {
      "@/lib/api": 'export const api = { artifactFileUrl: (uuid) => `/api/artifacts/${uuid}/file` };',
      "@/lib/node-run-status": "export const MIN_GENERAL_PLAN_CHARS = 100;",
      "@/lib/node-prompts": "export const isEnrichNode = () => false;",
      "@/lib/xlsx-sheets": "export const projectHasXlsx = () => false; export const ROW_VOICEOVER_V8 = 0; export const SHEET_PLAN_V8 = '';",
    };
    if (specifier in stubs) {
      return { url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}`, shortCircuit: true };
    }
    if (specifier === "@/lib/item-characteristics") {
      return nextResolve(new URL("./item-characteristics.ts", import.meta.url).href, context);
    }
    return nextResolve(specifier, context);
  },
});
const { resolveNodeResult } = await import("./node-result-resolver.ts");
hooks.deregister();

function context(shots: string[], extra: Record<string, unknown> = {}) {
  return {
    project: null,
    assets: [],
    frames: [],
    mediaVideos: [],
    mediaImages: Array.from({ length: 40 }, (_, i) => ({
      id: String(i), kind: "images", label: `Кадр ${i + 1}`, preview_url: null,
    })),
    artifacts: shots.map((shot, i) => ({
      uuid: shot, kind: "scene_image", path: `shots/${shot}.png`,
      meta: { shot_id: shot, frame_number: i + 1, mtime: 123 },
    })),
    ...extra,
  } as unknown as Parameters<typeof resolveNodeResult>[1];
}

for (const nodeType of ["images", "hitl_images"]) {
  test(`${nodeType}: first generated shot stays visible among pending scene placeholders`, () => {
    const result = resolveNodeResult(nodeType, context(["S1-K1"]), "running");
    assert.equal(result.hasResult, true);
    assert.equal(result.itemCount, 1);
    assert.equal(result.items[0].label, "S1-K1");
    assert.equal(result.items[0].frameNumber, 1);
    assert.equal(result.items[0].previewUrl, "/api/artifacts/S1-K1/file?v=123");
  });
}

test("shot results use natural shot order and preserve scene frame numbers", () => {
  const result = resolveNodeResult("images", context(["S10-K1", "S2-K10", "S2-K2"]));
  assert.deepEqual(result.items.map((item) => item.label), ["S2-K2", "S2-K10", "S10-K1"]);
  assert.deepEqual(result.items.map((item) => item.frameNumber), [3, 2, 1]);
});

test("pending scenes alone remain empty", () => {
  const result = resolveNodeResult("images", context([]), "running");
  assert.equal(result.hasResult, false);
  assert.equal(result.itemCount, 0);
});

test("locations_light shows ready location previews while the node is running", () => {
  const result = resolveNodeResult(
    "locations_light",
    context([], {
      lightLocations: {
        total: 2,
        ready: 1,
        stale: 0,
        items: [
          {
            code: "loc_a", location_id: "loc_a", name: "Hall",
            preview_url: "/lit-a.png", image_path: "C:/lit-a.png",
          },
          {
            code: "loc_b", location_id: "loc_b", name: "Yard",
            preview_url: null, image_path: null,
          },
        ],
      },
    }),
    "running",
  );
  assert.equal(result.hasResult, true);
  assert.equal(result.itemCount, 1);
  assert.equal(result.items[0].kind, "image");
  assert.equal(result.items[0].label, "Hall");
  assert.equal(result.items[0].previewUrl, "/lit-a.png");
  assert.equal(result.summary, "1 со светом · 2 локаций");
});

test("images_light shows ready lit frame previews while the node is running", () => {
  const result = resolveNodeResult(
    "images_light",
    context([], {
      lightFrames: {
        total: 1,
        ready: 1,
        stale: 0,
        items: [
          {
            shot_id: "S1-K1", location_id: "loc_a", name: "S1-K1",
            preview_url: "/lit-frame.png", image_path: "C:/lit-frame.png",
          },
        ],
      },
    }),
    "running",
  );
  assert.equal(result.hasResult, true);
  assert.equal(result.items[0].previewUrl, "/lit-frame.png");
  assert.equal(result.items[0].label, "S1-K1");
  assert.equal(result.summary, "1 со светом · 1 кадров");
});

test("light image node without ready previews has no compact result", () => {
  const result = resolveNodeResult(
    "locations_light",
    context([], {
      lightLocations: { total: 2, ready: 0, stale: 0, items: [] },
    }),
    "running",
  );
  assert.equal(result.hasResult, false);
  assert.equal(result.itemCount, 0);
});
