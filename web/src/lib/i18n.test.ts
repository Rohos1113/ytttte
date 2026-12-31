/**
 * Unit-тесты i18n-ядра и prefs-стора (node:test, без DOM-библиотек).
 *
 * Проверяют:
 *  - fallback на русский, интерполяцию `{var}`, переключение ru/en;
 *  - целостность EN-словарей: конфликты, плейсхолдеры, пустые ключи, кириллицу
 *    в переводах, ключи-не-русский-текст у namespace-ов i18n-core;
 *  - загрузку prefs, сохранение `theme`/неизвестных полей, подписки и
 *    применение языка/масштаба к DOM (на минимальной заглушке);
 *  - форматтеры дат/чисел/валюты/плюрализации, page-meta;
 *  - отсутствие остаточной кириллицы в файлах зоны i18n-core (AST-сканер).
 */

import assert from "node:assert/strict";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import {
  DEFAULT_LOCALE,
  EN_BY_NAMESPACE,
  EN_CONFLICTS,
  EN_MESSAGES,
  NAMESPACES,
  hasTranslation,
  interpolate,
  mergeMessages,
  placeholderNames,
  translate,
  type Namespace,
} from "../i18n/index.ts";
import {
  compareText,
  createFormat,
  formatDate,
  formatNumber,
  formatRelative,
  formatRub,
  plural,
  toDate,
} from "../i18n/format.ts";
import { resolvePageMeta } from "../i18n/page-meta.ts";
import { formatIssue, hasCyrillic, scanFile, scanPaths } from "../i18n/scan.ts";
import {
  DEFAULT_PREFS,
  PREFS_KEY,
  applyUserPrefs,
  getPrefsSnapshot,
  normalizePrefs,
  readUserPrefs,
  resetUserPrefsCache,
  subscribeUserPrefs,
  updateUserPrefs,
} from "./user-prefs.ts";

const WEB_SRC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const OWN_NAMESPACES: Namespace[] = ["misc", "shell", "sidebar", "home", "profile"];
/** Зона, которую переводит i18n-core (см. README.md). */
const CORE_COVERAGE_PATHS = [
  "components/shell",
  "components/home",
  "components/panels/top",
  "components/sidebar/project-sidebar.tsx",
].map((rel) => path.join(WEB_SRC, rel));

/* ------------------------------------------------------------------ */
/* Ядро                                                                */
/* ------------------------------------------------------------------ */

test("interpolate подставляет {var} и не трогает неизвестные плейсхолдеры", () => {
  assert.equal(interpolate("Было {n} ошибок", { n: 3 }), "Было 3 ошибок");
  assert.equal(interpolate("Проект «{name}»", { name: "Кот" }), "Проект «Кот»");
  assert.equal(interpolate("{a} + {b}", { a: 1, b: 2 }), "1 + 2");
  assert.equal(interpolate("Без переменных"), "Без переменных");
  assert.equal(interpolate("Осталось {left} из {total}", { left: 2 }), "Осталось 2 из {total}");
  assert.equal(interpolate("Значение {v}", { v: null }), "Значение {v}");
  assert.equal(interpolate("Ноль {v}", { v: 0 }), "Ноль 0");
  assert.equal(placeholderNames("Удалить «{name}»? {n}").join(","), "n,name");
});

test("translate: ru возвращает русский ключ, en — перевод или fallback", () => {
  assert.equal(translate("ru", "Проекты"), "Проекты");
  assert.equal(translate("ru", "Было {n}", { n: 2 }), "Было 2");
  assert.equal(translate("en", "Проекты"), "Projects");
  assert.equal(translate("en", "Было {n}", { n: 2 }), "Было 2"); // нет перевода → fallback на русский
  assert.equal(translate("en", "Такого ключа точно нет 12345"), "Такого ключа точно нет 12345");
  assert.equal(translate("en", "Закрыть", undefined, "canvas"), "Close"); // namespace пуст → общий каталог
  assert.equal(translate("en", "Баг", undefined, "shell"), "Bug"); // ключ своего namespace
  assert.equal(hasTranslation("en", "Проекты"), true);
  assert.equal(hasTranslation("en", "Проекты", "shell"), false);
  assert.equal(hasTranslation("ru", "Проекты"), true);
});

test("mergeMessages: первый namespace побеждает, конфликт фиксируется", () => {
  const merged = mergeMessages([
    { namespace: "misc", messages: { "Закрыть": "Close", "Общее": "Common" } },
    { namespace: "shell", messages: { "Закрыть": "Dismiss", "Общее": "Common", "Своё": "Own" } },
  ]);
  assert.equal(merged.messages["Закрыть"], "Close");
  assert.equal(merged.messages["Общее"], "Common");
  assert.equal(merged.messages["Своё"], "Own");
  assert.equal(merged.conflicts.length, 1);
  assert.deepEqual(merged.conflicts[0], {
    key: "Закрыть",
    firstNamespace: "misc",
    firstValue: "Close",
    duplicateNamespace: "shell",
    duplicateValue: "Dismiss",
  });
  assert.deepEqual(merged.sources["Закрыть"], ["misc", "shell"]);
});

/* ------------------------------------------------------------------ */
/* EN-словари                                                          */
/* ------------------------------------------------------------------ */

test("EN-словари: все namespace импортированы, конфликтов нет", () => {
  assert.deepEqual(EN_CONFLICTS, []);
  assert.equal(NAMESPACES.length, 17);
  assert.ok(NAMESPACES.includes("misc"));
  for (const ns of NAMESPACES) {
    assert.ok(EN_BY_NAMESPACE[ns], `нет словаря для namespace ${ns}`);
    assert.equal(typeof EN_BY_NAMESPACE[ns], "object");
  }
  assert.ok(Object.keys(EN_MESSAGES).length > 0);
  assert.ok("Проекты" in EN_MESSAGES);
});

test("EN-словари: ключи и переводы непустые, плейсхолдеры совпадают", () => {
  const problems: string[] = [];
  for (const ns of NAMESPACES) {
    for (const [key, value] of Object.entries(EN_BY_NAMESPACE[ns])) {
      if (!key || !value) problems.push(`${ns}: пустой ключ/перевод ${JSON.stringify(key)}`);
      if (key !== key.trim()) problems.push(`${ns}: пробелы по краям ключа ${JSON.stringify(key)}`);
      if (value !== value.trim()) problems.push(`${ns}: пробелы по краям перевода ${JSON.stringify(value)}`);
      const keyVars = placeholderNames(key).join(",");
      const valVars = placeholderNames(value).join(",");
      if (keyVars !== valVars) {
        problems.push(`${ns}: плейсхолдеры не совпадают: ${JSON.stringify(key)} → ${JSON.stringify(value)}`);
      }
    }
  }
  assert.deepEqual(problems, []);
});

test("EN-словари: в переводах нет кириллицы (кроме технических путей)", () => {
  const problems: string[] = [];
  for (const ns of NAMESPACES) {
    for (const [key, value] of Object.entries(EN_BY_NAMESPACE[ns])) {
      const rest = value.replace(/баги\/?/g, "");
      if (hasCyrillic(rest)) problems.push(`${ns}: ${JSON.stringify(key)} → ${JSON.stringify(value)}`);
    }
  }
  assert.deepEqual(problems, []);
});

test("EN-словари: ключи namespace-ов i18n-core — русский исходный текст", () => {
  const problems: string[] = [];
  for (const ns of OWN_NAMESPACES) {
    for (const key of Object.keys(EN_BY_NAMESPACE[ns])) {
      if (!hasCyrillic(key)) problems.push(`${ns}: ключ без кириллицы ${JSON.stringify(key)}`);
    }
  }
  assert.deepEqual(problems, []);
});

/* ------------------------------------------------------------------ */
/* Форматтеры и page-meta                                              */
/* ------------------------------------------------------------------ */

test("форматтеры: числа, рубли, даты, относительное время, плюрализация", () => {
  assert.equal(formatNumber("ru", 1284), new Intl.NumberFormat("ru-RU").format(1284));
  assert.equal(formatNumber("en", 1284), "1,284");
  assert.equal(formatRub("en", 1990), "1,990 ₽");
  assert.equal(formatRub("ru", 1990), "1 990 ₽");
  assert.equal(formatDate("en", "2026-01-05T10:00:00Z", { day: "numeric", month: "short", timeZone: "UTC" }), "Jan 5");
  assert.equal(formatDate("ru", "2026-01-05T10:00:00Z", { day: "numeric", month: "short", timeZone: "UTC" }), "5 янв.");
  assert.equal(formatDate("en", undefined), "—");
  assert.equal(toDate("2026-01-05T10:00:00")?.toISOString(), "2026-01-05T10:00:00.000Z");

  const now = Date.parse("2026-12-30T11:00:00Z");
  const fiveMinAgo = "2026-12-30T10:55:00Z";
  assert.equal(formatRelative("en", fiveMinAgo, now), "5 min. ago");
  assert.equal(formatRelative("ru", fiveMinAgo, now), "5 мин. назад");
  assert.equal(formatRelative("en", new Date(now - 3000), now), "just now");
  assert.equal(formatRelative("ru", new Date(now - 3000), now), "только что");
  assert.equal(formatRelative("en", null, now), "—");

  assert.equal(plural("ru", 1, { one: "проект", few: "проекта", many: "проектов", other: "проектов" }), "проект");
  assert.equal(plural("ru", 2, { one: "проект", few: "проекта", many: "проектов", other: "проектов" }), "проекта");
  assert.equal(plural("ru", 5, { one: "проект", few: "проекта", many: "проектов", other: "проектов" }), "проектов");
  assert.equal(plural("ru", 21, { one: "проект", few: "проекта", many: "проектов", other: "проектов" }), "проект");
  assert.equal(plural("en", 1, { one: "project", other: "projects" }), "project");
  assert.equal(plural("en", 2, { one: "project", other: "projects" }), "projects");

  const api = createFormat("en");
  assert.equal(api.number(1000), "1,000");
  assert.equal(api.rub(1990), "1,990 ₽");
  assert.equal(api.tag, "en-US");
  assert.equal(api.plural(1, { one: "day", other: "days" }), "day");
  assert.ok(compareText("ru", "а", "б") < 0);
});

test("page-meta: заголовки ru/en и fallback на layout", () => {
  assert.equal(resolvePageMeta("/profile", "en").title, "Profile · VIA");
  assert.equal(resolvePageMeta("/profile/", "ru").title, "Профиль · VIA");
  assert.equal(resolvePageMeta("/home", "en").title, "VIA — content factory for video");
  assert.equal(resolvePageMeta("/admin", "en").title, "VIA — Admin panel");
  assert.equal(resolvePageMeta("/orchestrator", "en").title, "AI agent · VIA");
  assert.equal(resolvePageMeta("/orchestrator/reports", "en").title, "AI agent reports · VIA");
  assert.equal(resolvePageMeta("/unknown", "en").title, "VIA - video studio");
  assert.equal(resolvePageMeta("/", "ru").title, "VIA - видеостудия");
  assert.equal(resolvePageMeta("/unknown?x=1", "ru").description, resolvePageMeta("/", "ru").description);
});

/* ------------------------------------------------------------------ */
/* Prefs-стор и переключение языка                                     */
/* ------------------------------------------------------------------ */

type FakeStorage = {
  data: Map<string, string>;
  getItem: (key: string) => string | null;
  setItem: (key: string, value: string) => void;
  removeItem: (key: string) => void;
  clear: () => void;
  key: (index: number) => string | null;
  readonly length: number;
};

function makeStorage(): FakeStorage {
  const data = new Map<string, string>();
  return {
    data,
    getItem: (key) => (data.has(key) ? data.get(key)! : null),
    setItem: (key, value) => void data.set(key, String(value)),
    removeItem: (key) => void data.delete(key),
    clear: () => data.clear(),
    key: (index) => [...data.keys()][index] ?? null,
    get length() {
      return data.size;
    },
  };
}

type BrowserFixture = {
  storage: FakeStorage;
  root: {
    lang: string;
    attrs: Record<string, string>;
    style: Record<string, unknown>;
  } | null;
};

type SavedGlobals = { window?: unknown; document?: unknown; localStorage?: unknown };

function saveGlobals(): SavedGlobals {
  const g = globalThis as unknown as Record<string, unknown>;
  return { window: g.window, document: g.document, localStorage: g.localStorage };
}

function restoreGlobals(saved: SavedGlobals): void {
  const g = globalThis as unknown as Record<string, unknown>;
  for (const key of ["window", "document", "localStorage"] as const) {
    if (saved[key] === undefined) delete g[key];
    else g[key] = saved[key];
  }
  resetUserPrefsCache();
}

function installBrowser(withDocument = false): BrowserFixture {
  const storage = makeStorage();
  const target = new EventTarget() as EventTarget & { localStorage: FakeStorage };
  target.localStorage = storage;
  const g = globalThis as unknown as Record<string, unknown>;
  g.window = target;
  g.localStorage = storage;
  resetUserPrefsCache();

  let root: BrowserFixture["root"] = null;
  if (withDocument) {
    const style: Record<string, unknown> = {
      setProperty(name: string, value: string) {
        style[name] = value;
      },
    };
    const element = {
      lang: "ru",
      attrs: {} as Record<string, string>,
      style,
      setAttribute(name: string, value: string) {
        element.attrs[name] = value;
      },
    };
    root = element;
    g.document = { documentElement: element };
  }
  return { storage, root };
}

test("prefs: дефолты, нормализация и стабильный снимок", () => {
  assert.deepEqual(DEFAULT_PREFS, { theme: "dark", lang: "ru", fontScale: 100 });
  assert.deepEqual(normalizePrefs(null), DEFAULT_PREFS);
  assert.deepEqual(normalizePrefs({ theme: "dim", lang: "en", fontScale: 120 }), {
    theme: "dim",
    lang: "en",
    fontScale: 120,
  });
  assert.deepEqual(normalizePrefs({ theme: "neon", lang: "de", fontScale: 95 }), DEFAULT_PREFS);
  assert.deepEqual(normalizePrefs("мусор"), DEFAULT_PREFS);

  const saved = saveGlobals();
  try {
    installBrowser();
    const a = getPrefsSnapshot();
    const b = getPrefsSnapshot();
    assert.equal(a, b, "снимок должен быть стабильным для useSyncExternalStore");
    assert.deepEqual(a, DEFAULT_PREFS);
    updateUserPrefs({ lang: "en" });
    assert.notEqual(getPrefsSnapshot(), a);
    assert.equal(readUserPrefs().lang, "en");
  } finally {
    restoreGlobals(saved);
  }
});

test("prefs: updateUserPrefs сохраняет theme и неизвестные поля, переключает язык", () => {
  const saved = saveGlobals();
  try {
    const { storage } = installBrowser();
    storage.setItem(
      PREFS_KEY,
      JSON.stringify({ theme: "dim", lang: "ru", fontScale: 110, futureField: "keep" }),
    );
    resetUserPrefsCache();
    assert.deepEqual(readUserPrefs(), { theme: "dim", lang: "ru", fontScale: 110 });

    const notifications: string[] = [];
    const unsubscribe = subscribeUserPrefs(() => notifications.push(readUserPrefs().lang));

    // Главный баг: смена языка/шрифта не должна затирать theme.
    updateUserPrefs({ lang: "en" });
    assert.equal(notifications.length, 1);
    assert.equal(notifications[0], "en");
    assert.deepEqual(JSON.parse(storage.getItem(PREFS_KEY)!), {
      theme: "dim",
      lang: "en",
      fontScale: 110,
      futureField: "keep",
    });

    updateUserPrefs({ fontScale: 120 });
    assert.deepEqual(JSON.parse(storage.getItem(PREFS_KEY)!), {
      theme: "dim",
      lang: "en",
      fontScale: 120,
      futureField: "keep",
    });

    // Переключение языка реально меняет перевод (тот же путь, что у провайдера).
    assert.equal(translate(readUserPrefs().lang, "Проекты"), "Projects");
    updateUserPrefs({ lang: "ru" });
    assert.equal(translate(readUserPrefs().lang, "Проекты"), "Проекты");
    assert.equal(readUserPrefs().theme, "dim");
    assert.equal(notifications.length, 3);

    unsubscribe();
    // после отписки уведомлений нет
    updateUserPrefs({ fontScale: 110 });
    assert.equal(notifications.length, 3);
  } finally {
    restoreGlobals(saved);
  }
});

test("prefs: applyUserPrefs выставляет язык, data-lang и масштаб", () => {
  const saved = saveGlobals();
  try {
    const { root } = installBrowser(true);
    applyUserPrefs({ lang: "en", theme: "dark", fontScale: 110 });
    assert.equal(root?.lang, "en");
    assert.equal(root?.attrs["data-lang"], "en");
    assert.equal(root?.style["--vp-font-scale"], "1.1");
    assert.equal(root?.style.fontSize, "110%");
    assert.equal(root?.style.zoom, "1.1");

    // без явного lang берётся сохранённый (пусто → ru), масштаб 100 сбрасывает стили
    applyUserPrefs({ fontScale: 100 });
    assert.equal(root?.lang, "ru");
    assert.equal(root?.attrs["data-lang"], "ru");
    assert.equal(root?.style.fontSize, "");
    assert.equal(root?.style.zoom, "");
  } finally {
    restoreGlobals(saved);
  }
});

/* ------------------------------------------------------------------ */
/* Сканер остаточной кириллицы                                         */
/* ------------------------------------------------------------------ */

test("scan: находит литералы/JSX/шаблоны, игнорирует комментарии, импорты и пути", () => {
  const source = `
// Комментарий с кириллицей — не UI
import x from "./модуль";
const ok = t("Привет");
const bad = "Пока";
const path = "баги/";
const el = <div>Текст</div>;
const tpl = \`Было \${n} раз\`;
const noTpl = \`Привет\`;
`;
  const issues = scanFile("sample.tsx", source, { "Привет": "Hello", "Привет, {n}": "Hello, {n}" });
  const kinds = issues.map((issue) => issue.kind).sort();
  assert.deepEqual(kinds, ["jsx-text", "literal", "template"]);
  assert.deepEqual(
    issues.map((issue) => issue.text).sort(),
    ["Было ${…} раз", "Пока", "Текст"].sort(),
  );
  // предупреждение о шаблоне подсказывает синтаксис t(...)
  assert.match(issues.find((issue) => issue.kind === "template")!.message, /t\("/);
});

test("EN-покрытие: в файлах зоны i18n-core нет остаточной кириллицы", () => {
  const report = scanPaths(CORE_COVERAGE_PATHS, EN_MESSAGES);
  assert.ok(report.files.length >= 10, `ожидались файлы зоны, найдено ${report.files.length}`);
  const formatted = report.issues.map((issue) => formatIssue(issue, WEB_SRC));
  assert.deepEqual(formatted, [], `непереведённые строки:\n${formatted.join("\n")}`);
});
