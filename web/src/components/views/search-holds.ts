import type { ViewNode } from "../../lib/view-types";
import {
  facetLabels,
  fieldName,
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

type Preset = { key: string; label: string; group?: number };

/** The active filters as their tags: those of one group are one ("a or b"). A numbered key
 * (`name~1`, added to a favourite) stands apart. */
export function filterTags(active: string[], filters: Preset[]) {
  const of = (key: string) =>
    filters.find((filter) => filter.key === fieldName(key));
  const tags = new Map<string, string[]>();
  for (const key of active) {
    const tag = `${of(key)?.group ?? 0}${key.slice(fieldName(key).length)}`;
    tags.set(tag, [...(tags.get(tag) ?? []), key]);
  }
  return [...tags.values()].map((keys) => ({
    keys,
    label: keys.map((key) => of(key)?.label ?? key).join(" or "),
  }));
}

/** Whether one tag would hold both a filter of the favourite and another (an address from before
 * groups): the favourite's star would hide both, so it no longer stands for them. */
export function tornApart(
  left: ReturnType<typeof leftOfFavourite>,
  active: string[],
  filters: Preset[],
) {
  // before the list's filters are known, their groups are not either
  if (!left || left === "broken" || !filters.length) return false;
  return filterTags(active, filters).some(
    ({ keys }) =>
      new Set(keys.map((key) => left.held.has(`filter:${key}`))).size > 1,
  );
}

/** The filters after a press in the menu. What is added to a favourite must match it too, so
 * beside a held filter of its group it takes a number, as words do. */
export function toggledFilters(
  active: string[],
  filters: Preset[],
  key: string,
  held = new Set<string>(),
) {
  const others = active.filter((item) => fieldName(item) !== key);
  if (others.length < active.length) return others;
  let add = key;
  for (
    let n = 1;
    filterTags([...active, add], filters).some(
      (tag) =>
        tag.keys.includes(add) &&
        tag.keys.some((item) => held.has(`filter:${item}`)),
    );
    n++
  )
    add = `${key}~${n}`;
  return [...active, add];
}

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
  const heldKeys = heldTerms.map(termPart);
  const left = terms.filter((term) => !heldKeys.includes(termPart(term)));
  const held = new Set([
    // a tag is the favourite's when all of its words are
    ...heldTerms
      .filter(([key]) => !left.some(([at]) => at === key))
      .map(([key]) => `term:${key}`),
    ...heldFilters.map((key) => `filter:${key}`),
    ...heldLabels.map((label) => `domain:${label}`),
    ...(group ? ["group"] : []),
  ]);
  return {
    held,
    values: {
      // what was added is now the field's own again
      ...writeTerms(left.map(([key, text]) => [fieldName(key), text])),
      filter:
        [
          ...new Set(
            filters.filter((key) => !heldFilters.includes(key)).map(fieldName),
          ),
        ].join(",") || undefined,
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
    .map(fieldName)
    .find((field) => field && !known.includes(field));
  if (!unknown) return null;
  const kept = readTerms(params).filter(
    ([key]) => !fieldName(key) || known.includes(fieldName(key)),
  );
  return { unknown, values: writeTerms(kept) as Values };
}
