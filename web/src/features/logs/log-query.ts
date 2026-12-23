/** The query a Logs tab sends, read from the shared search bar's own state: the custom-filter
 * domain (source, severity, time) plus the search text. A source left unchosen is the default. */
export function logQuery(
  params: URLSearchParams,
  defaultSource: string,
  now: number,
): Record<string, string> {
  const leaves: unknown[][] = [];
  const walk = (item: unknown) => {
    if (!Array.isArray(item)) return;
    if (typeof item[0] === "string" && item[0] !== "&" && item[0] !== "|")
      leaves.push(item);
    else item.forEach(walk);
  };
  try {
    walk(JSON.parse(params.get("domain") ?? "[]"));
  } catch {
    // a damaged domain filters nothing
  }
  const query: Record<string, string> = {
    source: defaultSource,
    since: String(now - DEFAULT_SINCE_SECONDS),
  };
  const seconds = (value: unknown) =>
    String(Math.floor(Date.parse(String(value)) / 1000));
  for (const [key, operator, value] of leaves) {
    if (key === "source") query.source = String(value);
    else if (key === "severity") query.severity = String(value);
    else if (key === "at" && [">=", ">", "="].includes(String(operator)))
      query.since = seconds(value);
    else if (key === "at" && ["<=", "<"].includes(String(operator)))
      query.until = seconds(value);
  }
  const search = params.get("search");
  if (search)
    query[params.get("search_field") === "regex" ? "regex" : "text"] = search;
  return query;
}

/** With no time condition the tab shows the last day of the chosen source. */
export const DEFAULT_SINCE_SECONDS = 24 * 60 * 60;
