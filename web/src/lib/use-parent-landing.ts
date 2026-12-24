import { useQuery } from "@tanstack/react-query";
import { usePointOn } from "./use-point-on";
import { recordQuery } from "./view-data";
import type { ModelConfig, ViewMetadata } from "./view-types";

/** A workspace child has one page, inside its parent's workspace, so its own address goes there.
 * A person who cannot read that parent keeps the plain record. Returns whether the page is still
 * being decided or left. */
export function useParentLanding(
  config: ModelConfig,
  id: string,
  parent: ViewMetadata["workspace_parent"],
): boolean {
  const child = useQuery({
    ...recordQuery(config.endpoint, id),
    enabled: Boolean(parent),
    retry: false,
  });
  const owner = parent && child.data?.[parent.parent_filter];
  const owned = useQuery({
    ...recordQuery(parent?.endpoint ?? "", String(owner)),
    enabled: owner != null,
    retry: false,
  });
  const href =
    parent && owner != null && owned.data
      ? `${parent.route}/${String(owner)}?view=workspace&child=${id}`
      : undefined;
  usePointOn(href);
  // A read that failed once is not waited for again: the record page reads it anew.
  const waiting = (query: typeof child) => !query.data && !query.errorUpdatedAt;
  if (!parent) return false;
  return Boolean(href) || waiting(child) || (owner != null && waiting(owned));
}
