import { modelRoute } from "../api/model-path";
import { pollInterval } from "./services";
import type { ListPage } from "./view-types";

/** The pace of a list of operations: the operation's own while a row on the page can still change. */
export function rowsInterval(endpoint: string, page?: ListPage) {
  if (endpoint !== modelRoute("operations.operation")) return false;
  for (const row of page?.results ?? []) {
    const pace = pollInterval("operation", String(row.state));
    if (pace) return pace;
  }
  return false;
}
