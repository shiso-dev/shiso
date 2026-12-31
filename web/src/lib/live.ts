import type { QueryFunctionContext } from "@tanstack/react-query";
import { readJSON } from "../api/client";
import { modelRoute } from "../api/model-path";
import { refetching } from "./background";
import { GROUPS_AT_FULL_PACE, POLL_MANY_GROUPS_MS } from "./limits";
import { pollInterval, UNDER_WAY } from "./services";
import type { GroupPage, ListPage, RecordData } from "./view-types";

const operations = (endpoint: string) =>
  endpoint === modelRoute("operations.operation");

/** The pace of a list of operations: the operation's own while a row on the page can still change. */
export function rowsInterval(endpoint: string, page?: ListPage) {
  if (!operations(endpoint)) return false;
  for (const row of page?.results ?? []) {
    const pace = pollInterval("operation", String(row.state));
    if (pace) return pace;
  }
  return false;
}

/** The same pace for the group heads, while one of the operations they count can still change;
 * slower with many groups open, whose rows are read with them. */
export function groupsInterval(page?: GroupPage) {
  const pace = pollInterval("operation", page?.under_way ? "running" : "");
  const many = (page?.opened ?? 0) > GROUPS_AT_FULL_PACE;
  return pace && many ? POLL_MANY_GROUPS_MS : pace;
}

/** The group heads of a list. Those of operations also say whether one of them is under way, and
 * the rows under them are read again with them: head, pager and rows say the same. */
export async function readGroups(
  endpoint: string,
  params: URLSearchParams,
  context: Pick<QueryFunctionContext, "client" | "queryKey">,
): Promise<GroupPage> {
  const background = refetching(context);
  const read = () => readJSON<GroupPage>(`${endpoint}?${params}`, background);
  if (!operations(endpoint)) return read();
  const under = new URLSearchParams(params);
  under.delete("group_by");
  under.set("page_size", "1");
  const term = ["state", "in", UNDER_WAY];
  const domain: unknown[] = JSON.parse(under.get("domain") ?? "[]");
  under.set(
    "domain",
    JSON.stringify(domain.length ? ["&", ...domain, term] : [term]),
  );
  // asked before the heads: what ends in between is in the heads already
  const { count } = await readJSON<ListPage>(
    `${endpoint}?${under}`,
    background,
  );
  const page = await read();
  const rows = { queryKey: ["list", endpoint] };
  const opened = context.client
    .getQueryCache()
    .findAll({ ...rows, type: "active" }).length;
  // one read of a group at a time: a slow one is left to finish, not started anew
  if (background)
    void context.client.invalidateQueries(rows, { cancelRefetch: false });
  return { ...page, under_way: count > 0, opened };
}

/** The pace of a record's page: an operation follows its own state, another record the work on it
 * (a job of its own that is not over, or its latest operation). */
export function recordInterval(
  model: string,
  record?: RecordData,
  working = false,
) {
  if (model === "operations.Operation")
    return pollInterval("operation", String(record?.state));
  const summary = record?.summary as
    { latest_operation?: { state?: string } } | undefined;
  return pollInterval(
    "operation",
    working ? "running" : (summary?.latest_operation?.state ?? ""),
  );
}
