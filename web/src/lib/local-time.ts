const MS_PER_MINUTE = 60_000;

/** A moment with its date and time, in the person's time zone: "31 Dec 2026, 14:05". */
export function exactTime(date: Date): string {
  return date.toLocaleString("en-GB", {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

/** A stored moment as the value of a `datetime-local` box: the person's own time to the minute,
 * without a zone. */
export function toLocalInput(value: unknown): string {
  const date = new Date(typeof value === "string" ? value : NaN);
  if (Number.isNaN(date.getTime())) return "";
  return new Date(date.getTime() - date.getTimezoneOffset() * MS_PER_MINUTE)
    .toISOString()
    .slice(0, "yyyy-mm-ddThh:mm".length);
}

/** What was typed in such a box as an exact moment. Anything else goes to the server as it is. */
export function fromLocalInput(value: unknown): unknown {
  const date = new Date(typeof value === "string" ? value : NaN);
  return Number.isNaN(date.getTime()) ? value : date.toISOString();
}
