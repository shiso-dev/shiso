const MS_PER_MINUTE = 60_000;

/** A stored moment as the value of a `datetime-local` box: the person's own time, without a zone. */
export function toLocalInput(value: unknown): string {
  const date = new Date(typeof value === "string" ? value : NaN);
  if (Number.isNaN(date.getTime())) return "";
  return new Date(date.getTime() - date.getTimezoneOffset() * MS_PER_MINUTE)
    .toISOString()
    .replace(/(:00)?(\.000)?Z$/, "");
}

/** What was typed in such a box as an exact moment. Anything else goes to the server as it is. */
export function fromLocalInput(value: unknown): unknown {
  const date = new Date(typeof value === "string" ? value : NaN);
  return Number.isNaN(date.getTime()) ? value : date.toISOString();
}
