import type { ViewNode } from "../../lib/view-types";
import {
  facetLabels,
  readTerms,
  removeLeaf,
  writeTerms,
  type Term,
} from "./domain-facets";

export type Values = Record<string, string | undefined>;

const HELD = ["search", "search_field", "filter", "domain", "group_by"];

/** What an applied favourite put into the address, kept beside its name. */
export const holdsOf = (values: Values) =>
  JSON.stringify(
    Object.fromEntries(HELD.map((key) => [key, values[key]])) as Values,
  );

export const termPart = (term: Term) => JSON.stringify(term);
const list = (value: string | null) => (value ?? "").split(",").filter(Boolean);

/** What of the address is the favourite's (`held`: the words and keys of the tags it stands for),
 * and the change that clears it. Null without a note of it, "broken" once a part is gone. */
export function leftOfFavourite(
  params: URLSearchParams,
  fields: ViewNode["filter_options"],
) {
  const note = params.get("favorite_holds");
  if (!note) return null;
  let holds: URLSearchParams;
  try {
    holds = new URLSearchParams(JSON.parse(note) as Record<string, string>);
  } catch {
    return null; // an address somebody edited by hand
  }
  const terms = readTerms(params);
  const heldTerms = readTerms(holds);
  const filters = list(params.get("filter"));
  const heldFilters = list(holds.get("filter"));
  let domain = params.get("domain") ?? undefined;
  const labels = domain ? facetLabels(domain, fields) : [];
  const heldLabels = holds.get("domain")
    ? facetLabels(holds.get("domain")!, fields)
    : [];
  const group = holds.get("group_by");
  if (
    !heldTerms.every((held) => terms.map(termPart).includes(termPart(held))) ||
    !heldFilters.every((key) => filters.includes(key)) ||
    !heldLabels.every((label) => labels.includes(label)) ||
    (group && params.get("group_by") !== group)
  )
    return "broken";
  for (let at = labels.length - 1; at >= 0; at--)
    if (heldLabels.includes(labels[at]!)) domain = removeLeaf(domain!, at);
  const held = new Set([
    ...heldTerms.map(termPart),
    ...heldFilters.map((key) => `filter:${key}`),
    ...heldLabels.map((label) => `domain:${label}`),
    ...(group ? ["group"] : []),
  ]);
  return {
    held,
    values: {
      ...writeTerms(terms.filter((term) => !held.has(termPart(term)))),
      filter:
        filters.filter((key) => !heldFilters.includes(key)).join(",") ||
        undefined,
      domain,
      ...(group && { group_by: undefined, expanded: undefined }),
      favorite: undefined,
      favorite_holds: undefined,
    } as Values,
  };
}

/** The address without the searches by a field the list does not know, and the first such field;
 * null where it knows them all. */
export function withoutUnknownSearches(
  params: URLSearchParams,
  known: string[],
) {
  const unknown = (params.get("search_field") ?? "")
    .split(",")
    .find((field) => field && !known.includes(field));
  if (!unknown) return null;
  const kept = readTerms(params).filter(
    ([field]) => !field || known.includes(field),
  );
  return { unknown, values: writeTerms(kept) as Values };
}
