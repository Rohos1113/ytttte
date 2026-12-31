import { readUserPrefs } from "./user-prefs.ts";

function labelLang(): "ru" | "en" {
  try {
    return readUserPrefs().lang === "en" ? "en" : "ru";
  } catch {
    return "ru";
  }
}

const PHASE_RU: Record<string, string> = {
  reserved: "Запрос разрешён", submitted: "Запрос отправлен",
  queued: "В очереди провайдера", running: "Генерация выполняется",
  completed: "Провайдер сообщил о готовности", downloading: "Скачивание",
  verifying: "Проверка файла", verified: "Файл проверен",
  failed: "Результат отклонён", cancelled: "Отмена подтверждена провайдером",
  unknown: "Результат неизвестен — нужен человек",
};

const PHASE_EN: Record<string, string> = {
  reserved: "Request authorized", submitted: "Request sent",
  queued: "Queued at provider", running: "Generation in progress",
  completed: "Provider reported completion", downloading: "Downloading",
  verifying: "Verifying file", verified: "File verified",
  failed: "Result rejected", cancelled: "Cancellation confirmed by provider",
  unknown: "Result unknown — a human is needed",
};

export function mediaPhase(phase: string): string {
  const en = labelLang() === "en";
  return (en ? PHASE_EN : PHASE_RU)[phase] ?? (en ? "State unknown" : "Состояние неизвестно");
}

export function mediaVerification(status?: string): string {
  const en = labelLang() === "en";
  if (status === "passed") {
    return en
      ? "File structure verified; content quality was not evaluated"
      : "Структура файла проверена; качество содержания не оценивалось";
  }
  if (status === "failed") {
    return en ? "File verification failed" : "Проверка файла не пройдена";
  }
  return en ? "Result verification not confirmed" : "Проверка результата не подтверждена";
}

export function artifactLink(uuid: string, projectId: number | null | undefined): string | null {
  return /^[a-f0-9]{32}$/.test(uuid) && typeof projectId === "number"
    && Number.isSafeInteger(projectId) && projectId > 0
    ? `/api/artifacts/${uuid}/file?project_id=${projectId}` : null;
}

export function imagePreviewLink(
  kind: string,
  job: {phase: string; verification?: {status?: string}; artifact_uuid?: string | null},
  projectId: number | null | undefined,
): string | null {
  if (kind !== "image" || job.phase !== "verified" || job.verification?.status !== "passed"
      || typeof job.artifact_uuid !== "string") return null;
  return artifactLink(job.artifact_uuid, projectId);
}

export function publicationSummary(status?: string): string {
  const en = labelLang() === "en";
  const validation = en
    ? status === "passed" ? "File verified"
      : status === "failed" ? "File failed verification" : "File readiness not confirmed"
    : status === "passed" ? "Файл проверен"
      : status === "failed" ? "Файл не прошёл проверку" : "Готовность файла не подтверждена";
  return en
    ? `${validation}. Publishing is disabled — only dry-run is available.`
    : `${validation}. Публикация выключена — доступен только dry-run.`;
}
