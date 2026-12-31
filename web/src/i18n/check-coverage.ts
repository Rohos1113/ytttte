/**
 * CLI: остаточная кириллица в компонентах.
 *
 *   cd web
 *   node --experimental-strip-types src/i18n/check-coverage.ts [пути…]
 *
 * Пути — относительно `web/src` (или абсолютные, или от `web/`). Без аргументов
 * проверяется зона i18n-core: components/shell, components/home,
 * components/panels/top, components/sidebar/project-sidebar.tsx.
 *
 * Код возврата 1, если есть непереведённые литералы/JSX-текст или шаблонные
 * строки с кириллицей. Подробности и контракт — README.md.
 */

import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { EN_MESSAGES } from "./index.ts";
import { formatIssue, scanPaths } from "./scan.ts";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB_SRC = path.resolve(HERE, "..");
const WEB_ROOT = path.resolve(WEB_SRC, "..");

const DEFAULT_TARGETS = [
  "components/shell",
  "components/home",
  "components/panels/top",
  "components/sidebar/project-sidebar.tsx",
];

function resolveTarget(arg: string): string {
  if (path.isAbsolute(arg)) return arg;
  const fromSrc = path.resolve(WEB_SRC, arg);
  if (existsSync(fromSrc)) return fromSrc;
  const fromWeb = path.resolve(WEB_ROOT, arg);
  if (existsSync(fromWeb)) return fromWeb;
  return fromSrc;
}

const args = process.argv.slice(2).filter((arg) => !arg.startsWith("--"));
const targets = (args.length > 0 ? args : DEFAULT_TARGETS).map(resolveTarget);
const report = scanPaths(targets, EN_MESSAGES);

if (report.files.length === 0) {
  console.error("Не найдено ни одного файла для проверки. Проверьте пути.");
  process.exitCode = 1;
} else if (report.issues.length === 0) {
  console.log(`OK: ${report.files.length} файл(ов), остаточной кириллицы нет.`);
} else {
  console.error(`Найдено проблем: ${report.issues.length} в ${report.files.length} файл(ах).`);
  for (const issue of report.issues) console.error(formatIssue(issue, WEB_SRC));
  console.error(
    '\nДобавьте переводы в свой en/<namespace>.ts или замените шаблонные строки на t("…{var}", { var }).',
  );
  process.exitCode = 1;
}
