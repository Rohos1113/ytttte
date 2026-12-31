import assert from "node:assert/strict";
import test from "node:test";
import { composeItemText, resolveItemAttrs } from "./item-characteristics.ts";

const legacyText = "Старое имя. Старое описание. Старый вид";

test("explicitly cleared item_attrs fields do not bring back the old descriptions", () => {
  const project = {
    item_descriptions: [legacyText],
    meta: {
      item_attrs: {
        "1": { name: "Новое имя", description: "", look: "Новый вид" },
      },
    },
  };
  const entity = {
    type: "prop",
    code: "p01",
    name: "Старое имя из сущности",
    attrs: { description: "Описание из сущности", look: "Вид из сущности" },
  };

  assert.deepEqual(resolveItemAttrs(project, 1, [entity]), {
    name: "Новое имя",
    description: "",
    look: "Новый вид",
  });
});

test("an item with all fields cleared stays empty instead of falling back to legacy text", () => {
  const project = {
    item_descriptions: [legacyText],
    meta: {
      item_attrs: {
        "1": { name: "", description: "", look: "" },
      },
    },
  };

  assert.deepEqual(resolveItemAttrs(project, 1), {
    name: "",
    description: "",
    look: "",
  });
});

test("projects without item_attrs still read the legacy description", () => {
  const project = { item_descriptions: ["Старое описание"], meta: {} };

  assert.deepEqual(resolveItemAttrs(project, 1), {
    name: "",
    description: "Старое описание",
    look: "",
  });
});

test("legacy «name — description» is split instead of duplicated in the description", () => {
  const project = {
    item_descriptions: ["кадила — Тяжёлые металлические чаши"],
    meta: {},
  };

  assert.deepEqual(resolveItemAttrs(project, 1), {
    name: "кадила",
    description: "Тяжёлые металлические чаши",
    look: "",
  });
});

test("an item saved without an item_attrs record still falls back to the entity", () => {
  const project = { item_descriptions: [legacyText], meta: {} };
  const entity = {
    type: "prop",
    code: "p01",
    name: "Имя из сущности",
    attrs: { description: "Описание из сущности", look: "Вид из сущности" },
  };

  assert.deepEqual(resolveItemAttrs(project, 1, [entity]), {
    name: "Имя из сущности",
    description: "Описание из сущности",
    look: "Вид из сущности",
  });
});

test("composeItemText returns an empty string after the user clears every field", () => {
  assert.equal(composeItemText({ name: "", description: "", look: "" }), "");
});
