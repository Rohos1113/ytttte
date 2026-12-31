export type ItemAttrs = { name?: string; description?: string; look?: string };
type Entity = { type: string; code: string | null; name: string | null; attrs: Record<string, unknown> };
type Project = { item_descriptions?: string[] | null; meta?: Record<string, unknown> | null };

export function itemCode(index: number): string {
  return `p${String(index).padStart(2, "0")}`;
}

export function itemText(value: unknown): string {
  if (typeof value !== "string") return "";
  const text = value.trim();
  return /^p\d+$/i.test(text) ? "" : text;
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown> : {};
}

export function itemAttrsMap(project: Project | undefined): Record<string, ItemAttrs> {
  return record(project?.meta?.item_attrs) as Record<string, ItemAttrs>;
}

/** Resolve by code, never by entity array order or unrelated scene mentions. */
/** Старые проекты хранили item_descriptions строкой «имя — описание». */
function splitLegacyItem(text: string): { name: string; description: string } {
  const match = /^(.{1,160}?)\s+[—–]\s+([\s\S]+)$/.exec(text);
  if (!match) return { name: "", description: text };
  return { name: match[1].trim(), description: match[2].trim() };
}

export function resolveItemAttrs(project: Project | undefined, index: number, entities: Entity[] = []): ItemAttrs {
  const code = itemCode(index);
  const map = itemAttrsMap(project);
  const numeric = record(map[String(index)]);
  const coded = record(map[code]);
  const entity = entities.find((row) => row.type === "prop" && row.code?.toLowerCase() === code);
  const db = record(entity?.attrs);
  const legacy = splitLegacyItem(itemText(project?.item_descriptions?.[index - 1]));
  // Новый редактор пишет все три поля сразу. Пустое поле там — это
  // осознанно очищенное значение, а не повод вернуть старую строку из
  // item_descriptions или сущности. Откатываемся только если ключа в
  // item_attrs ещё нет (старые проекты до появления редактора).
  const field = (key: keyof ItemAttrs): string | null => {
    if (Object.prototype.hasOwnProperty.call(numeric, key)) return itemText(numeric[key]);
    if (Object.prototype.hasOwnProperty.call(coded, key)) return itemText(coded[key]);
    return null;
  };
  return {
    name: field("name") ?? (itemText(entity?.name) || legacy.name),
    description:
      field("description") ??
      (itemText(db.description) || legacy.description),
    look: field("look") ?? itemText(db.look),
  };
}

export function composeItemText(attrs: ItemAttrs): string {
  return [attrs.name, attrs.description, attrs.look].map(itemText).filter(Boolean).join(". ");
}
