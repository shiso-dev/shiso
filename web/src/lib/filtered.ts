/** Whether the address hides rows: a search, a filter, a domain or one of the list's own filter
 * parameters. The view, the page or the order never do. */
export function isFiltered(params: URLSearchParams, own: { key: string }[]) {
  const filtering = new Set([
    "search",
    "filter",
    "domain",
    ...own.map((option) => option.key),
  ]);
  return [...params.keys()].some((key) => filtering.has(key));
}
