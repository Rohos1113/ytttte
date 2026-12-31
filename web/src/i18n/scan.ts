/**
 * Проверка «остаточной кириллицы»: находит русские строковые литералы,
 * JSX-текст и шаблонные строки с кириллицей, которых нет в EN-каталоге.
 *
 * Это эвристика по AST (TypeScript), а не полноценный линтер:
 *  - комментарии, regex и импорты игнорируются;
 *  - технические пути (`баги/`) не считаются UI-текстом;
 *  - `t("...")` — обычный строковый литерал, проверяется на наличие в словаре;
 *  - шаблонные строки с `${...}` и кириллицей всегда считаются проблемой:
 *    их нужно переписать на `t("...{var}", { var })`.
 *
 * Используется в `check-coverage.ts` (CLI) и `src/lib/i18n.test.ts`.
 */

import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import ts from "typescript";

import { EN_MESSAGES } from "./index.ts";

export type CoverageIssueKind = "literal" | "jsx-text" | "template";

export type CoverageIssue = {
  file: string;
  line: number;
  column: number;
  kind: CoverageIssueKind;
  text: string;
  message: string;
};

/**
 * Технические строки, которые не переводятся (пути/имена файлов и
 * ключевые подстроки эвристик). `PERK_ICON` в factory-cards сопоставляет
 * иконки по русским подстрокам исходных perks — это логика, а не UI-текст.
 */
export const TECHNICAL_ALLOWLIST: readonly string[] = [
  "баги/",
  "баги",
  "оркестр",
  "агент",
  "шаблон",
  "отчёт",
  "аналит",
  "промт",
  "стил",
  "распис",
  "очеред",
  "бэкап",
  "команд",
  "публик",
  "экспорт",
  "механ",
  "поддерж",
];

const CYRILLIC_RE = /[А-Яа-яЁё]/;

export function hasCyrillic(text: string): boolean {
  return CYRILLIC_RE.test(text);
}

function normalizeJsxText(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

function scriptKindFor(filePath: string): ts.ScriptKind {
  const ext = path.extname(filePath).toLowerCase();
  if (ext === ".tsx") return ts.ScriptKind.TSX;
  if (ext === ".jsx") return ts.ScriptKind.JSX;
  if (ext === ".js") return ts.ScriptKind.JS;
  return ts.ScriptKind.TS;
}

/**
 * Сканирует один файл. Возвращает только проблемы (пустой массив — чисто).
 * `messages` можно подменить в тестах сканера.
 */
export function scanFile(
  filePath: string,
  sourceText: string,
  messages: Record<string, string> = EN_MESSAGES,
): CoverageIssue[] {
  const sourceFile = ts.createSourceFile(
    filePath,
    sourceText,
    ts.ScriptTarget.Latest,
    true,
    scriptKindFor(filePath),
  );
  const issues: CoverageIssue[] = [];

  const add = (node: ts.Node, kind: CoverageIssueKind, text: string, message: string) => {
    const start = node.getStart(sourceFile);
    const { line, character } = sourceFile.getLineAndCharacterOfPosition(start);
    issues.push({ file: filePath, line: line + 1, column: character + 1, kind, text, message });
  };

  const checkLiteral = (node: ts.Node, text: string) => {
    if (!hasCyrillic(text)) return;
    if (TECHNICAL_ALLOWLIST.includes(text)) return;
    if (text in messages) return;
    add(
      node,
      "literal",
      text,
      `нет в EN-каталоге: добавьте "${text}" в свой en/<namespace>.ts`,
    );
  };

  const visit = (node: ts.Node): void => {
    // Импорты/экспорты модулей — не UI.
    if (
      ts.isImportDeclaration(node) ||
      ts.isExportDeclaration(node) ||
      ts.isImportEqualsDeclaration(node)
    ) {
      return;
    }

    if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
      checkLiteral(node, node.text);
      return;
    }

    if (ts.isTemplateExpression(node)) {
      const statics = [node.head.text, ...node.templateSpans.map((span) => span.literal.text)];
      const joined = statics.join("${…}");
      if (hasCyrillic(joined)) {
        add(
          node,
          "template",
          joined.replace(/\s+/g, " ").trim(),
          "шаблонная строка с кириллицей: замените на t(\"…{var}\", { var })",
        );
      }
      // выражения внутри ${...} могут содержать свои литералы
      for (const span of node.templateSpans) visit(span.expression);
      return;
    }

    if (ts.isJsxText(node)) {
      const text = normalizeJsxText(node.text);
      if (!text || !hasCyrillic(text)) return;
      if (TECHNICAL_ALLOWLIST.includes(text)) return;
      if (text in messages) return;
      add(
        node,
        "jsx-text",
        text,
        `непереведённый JSX-текст: оберните в {t("${text}")} и добавьте ключ в en/<namespace>.ts`,
      );
      return;
    }

    ts.forEachChild(node, visit);
  };

  visit(sourceFile);
  issues.sort((a, b) => a.line - b.line || a.column - b.column);
  return issues;
}

/** Сканирует файл с диска. */
export function scanFileOnDisk(
  filePath: string,
  messages: Record<string, string> = EN_MESSAGES,
): CoverageIssue[] {
  return scanFile(filePath, readFileSync(filePath, "utf8"), messages);
}

const SOURCE_EXT_RE = /\.(?:tsx?|jsx?)$/;

/** Рекурсивно собирает .ts/.tsx/.js/.jsx файлы (без .d.ts, .test., node_modules). */
export function collectSourceFiles(inputs: readonly string[]): string[] {
  const out: string[] = [];
  const walk = (target: string): void => {
    let stat;
    try {
      stat = statSync(target);
    } catch {
      return;
    }
    if (stat.isDirectory()) {
      for (const entry of readdirSync(target).sort()) {
        if (entry === "node_modules" || entry.startsWith(".")) continue;
        walk(path.join(target, entry));
      }
      return;
    }
    if (!SOURCE_EXT_RE.test(target)) return;
    if (target.endsWith(".d.ts") || /\.(?:test|spec)\.[cm]?[jt]sx?$/.test(target)) return;
    out.push(target);
  };
  for (const input of inputs) walk(input);
  return out;
}

export type CoverageReport = {
  files: string[];
  issues: CoverageIssue[];
};

/** Сканирует набор файлов/каталогов. */
export function scanPaths(
  inputs: readonly string[],
  messages: Record<string, string> = EN_MESSAGES,
): CoverageReport {
  const files = collectSourceFiles(inputs);
  const issues = files.flatMap((file) => scanFileOnDisk(file, messages));
  return { files, issues };
}

export function formatIssue(issue: CoverageIssue, baseDir?: string): string {
  const file = baseDir ? path.relative(baseDir, issue.file) : issue.file;
  return `${file}:${issue.line}:${issue.column} [${issue.kind}] ${JSON.stringify(issue.text)} — ${issue.message}`;
}
