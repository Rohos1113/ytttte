import { readUserPrefs } from "./user-prefs.ts";

const INPUT_KIND_EN: Record<string, string> = {
  "«Тема»": "“Topic”",
  "«Сценарий»": "“Script”",
  "план проекта": "project plan",
};

function localizeSummaryLine(line: string): string {
  let m = /^сцены по плану: вход (.+?) (\d+) зн\., фрагментов (\d+), пунктов (\d+), сцен (\d+), ячеек (\d+), проверка: базовая целостность ответа(?:, кодов персонажей (\d+))?$/.exec(line);
  if (m) {
    const kind = INPUT_KIND_EN[m[1]] ?? m[1];
    return `Scenes per plan: input ${kind} ${m[2]} chars, fragments ${m[3]}, items ${m[4]}, scenes ${m[5]}, cells ${m[6]}, check: basic response integrity${m[7] ? `, character codes ${m[7]}` : ""}`;
  }
  m = /^персонажи: (\d+) записей, записано (\d+), в архиве (\d+), кодов в сценах (\d+), R-CAST-DUP pass$/.exec(line);
  if (m) return `Characters: ${m[1]} records, written ${m[2]}, archived ${m[3]}, codes in scenes ${m[4]}, R-CAST-DUP pass`;
  m = /^диалоги: сцен с речью (\d+), R-DLG-FORM\/SPEAKER pass$/.exec(line);
  if (m) return `Dialogue: scenes with speech ${m[1]}, R-DLG-FORM/SPEAKER pass`;
  m = /^Локации: (\d+), сцен: (\d+)$/.exec(line);
  if (m) return `Locations: ${m[1]}, scenes: ${m[2]}`;
  m = /^Логика: сцен (\d+), персонажей в кадре — по реестру (\d+)$/.exec(line);
  if (m) return `Logic: scenes ${m[1]}, on-screen characters — per registry ${m[2]}`;
  m = /^предметы: (\d+) записей, описаний (\d+), в Entity\(prop\) (\d+); порядок = predmet1\.\.(\d+)$/.exec(line);
  if (m) return `Items: ${m[1]} records, descriptions ${m[2]}, in Entity(prop) ${m[3]}; order = predmet1..${m[4]}`;
  return line;
}

/**
 * EN display for deterministic node reply summaries (see plan_cinema/nodes.py).
 * Stored results are not changed; prose, prompts and unknown lines pass through.
 */
export function localizedResultSummary(text: string | null | undefined): string | null {
  if (!text) return text ?? null;
  if (readUserPrefs().lang !== "en") return text;
  return text.split("\n").map(localizeSummaryLine).join("\n");
}
