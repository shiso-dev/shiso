function messages(value: unknown, path = ""): string[] {
  if (Array.isArray(value) && value.length)
    return value.flatMap((item) => messages(item, path));
  if (value && typeof value === "object" && Object.keys(value).length)
    return Object.entries(value).flatMap(([key, item]) =>
      messages(item, path ? `${path}.${key}` : key),
    );
  return [
    `${path ? `${path}: ` : ""}${typeof value === "string" ? value : (JSON.stringify(value) ?? String(value))}`,
  ];
}

export function lineErrors(
  value: unknown,
  columns: { name: string; label: string }[],
) {
  const rows =
    Array.isArray(value) &&
    value.every((row) => row && typeof row === "object" && !Array.isArray(row))
      ? value.map((row, index) => [String(index), row] as const)
      : value &&
          typeof value === "object" &&
          Object.keys(value).every((key) => /^\d+$/.test(key))
        ? Object.entries(value)
        : null;
  if (!rows) return formErrors(value, new Set()).alert;
  const result = rows.flatMap(([index, row]) =>
    !row || typeof row !== "object" || Array.isArray(row)
      ? messages(row, `Row ${Number(index) + 1}`)
      : Object.entries(row as Record<string, unknown>).flatMap(
          ([name, detail]) =>
            messages(
              detail,
              `Row ${Number(index) + 1}${name === "non_field_errors" ? "" : `, ${columns.find((column) => column.name === name)?.label ?? name}`}`,
            ),
        ),
  );
  return result.length ? result : messages(value);
}

export function formErrors(value: unknown, names: Set<string>) {
  const fields: Record<string, string[]> = {};
  const alert: string[] = [];
  if (value && typeof value === "object" && !Array.isArray(value)) {
    for (const [key, detail] of Object.entries(value)) {
      if (names.has(key)) fields[key] = messages(detail);
      else
        alert.push(
          ...messages(
            detail,
            key === "non_field_errors" || key === "detail" ? "" : key,
          ),
        );
    }
    if (!Object.keys(value).length) alert.push(...messages(value));
  } else alert.push(...messages(value));
  return { fields, alert };
}
