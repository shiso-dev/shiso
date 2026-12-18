import type { RecordData } from "./view-types";
export function recordName(
  record: RecordData,
  field: string,
  context = "",
  short = false,
) {
  const name = String(record[field] ?? "");
  const parent = String(record[context] ?? "");
  if (!parent) return name;
  if (short)
    return name.startsWith(parent + " / ")
      ? name.slice(parent.length + 3)
      : name;
  return name.startsWith(parent + " / ") ? name : `${parent} / ${name}`;
}
