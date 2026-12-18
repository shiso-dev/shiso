import type { QueryFunctionContext } from "@tanstack/react-query";

/** A refetch of data the page already shows (a poll, a refresh on window focus) is the page
 * acting, not the person. Pass the result to `readJSON` so the server does not count it as
 * activity (decision 0123). Typing, clicking and scrolling are reported by the shell instead. */
export const refetching = ({
  client,
  queryKey,
}: Pick<QueryFunctionContext, "client" | "queryKey">) =>
  client.getQueryData(queryKey) !== undefined;
