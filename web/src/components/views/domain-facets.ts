import type { ViewNode } from "../../lib/view-types";

type Leaf = [string, string, unknown];
const SIGNS: Record<string, string> = { ">=": "≥", "<=": "≤", "!=": "≠" };

/** The conditions of a custom-filter domain, when they are all joined by "and"; null when the
 * domain has an "or" or a "not" (it then stays one facet). */
function leaves(domain: string): Leaf[] | null {
  let tokens: unknown;
  try {
    tokens = JSON.parse(domain);
  } catch {
    return null;
  }
  if (!Array.isArray(tokens)) return null;
  const out: Leaf[] = [];
  for (const token of tokens) {
    if (token === "&") continue;
    if (!Array.isArray(token) || token.length !== 3) return null;
    out.push(token as Leaf);
  }
  return out;
}

const join = (items: Leaf[]) =>
  items.length
    ? JSON.stringify([...Array<string>(items.length - 1).fill("&"), ...items])
    : undefined;

/** One facet label per condition, as Odoo shows it: "Source: Odoo". */
export function facetLabels(
  domain: string,
  fields: NonNullable<ViewNode["filter_options"]> = [],
): string[] {
  const items = leaves(domain);
  if (!items) return ["Custom filter"];
  return items.map(([key, operator, value]) => {
    const field = fields.find((f) => f.key === key);
    const shown = [value]
      .flat()
      .map(
        (item) =>
          field?.choices?.find((c) => String(c.value) === String(item))
            ?.label ?? String(item),
      )
      .join(", ");
    const name = field?.label ?? key;
    return operator === "="
      ? `${name}: ${shown}`
      : `${name} ${SIGNS[operator] ?? operator} ${shown}`;
  });
}

/** The records that each condition on a link names, to be shown by their names; empty for a
 * condition on anything else. In the order of `facetLabels`. */
export function recordLeaves(
  domain: string,
  fields: NonNullable<ViewNode["filter_options"]> = [],
) {
  return (leaves(domain) ?? []).map(([key, , value]) => {
    const endpoint = fields.find((f) => f.key === key)?.endpoint;
    const ids = endpoint
      ? [value]
          .flat()
          .filter((id) => id != null)
          .map(String)
      : [];
    return { key, endpoint, ids };
  });
}

/** The domain without its index-th condition (the whole domain when it is not splittable). */
export function removeLeaf(domain: string, index: number): string | undefined {
  const items = leaves(domain);
  return items ? join(items.filter((_, i) => i !== index)) : undefined;
}

/** The fields a domain's conditions name. */
export const domainFields = (domain: string | null): string[] =>
  (domain && leaves(domain)?.map(([key]) => key)) || [];

/** A search of the address: the field it asks ("" for all fields) and the text. */
export type Term = [field: string, text: string];

/** A search of the address may carry a key of its own (`name~1`): words of one key mean either,
 * words of two keys must both match. This is the field it asks. */
export const fieldName = (key: string) => key.split("~")[0]!;

/** `search` holds one text per line, `search_field` as many fields, split by commas (the server
 * reads them the same way: `search_terms`). */
export function readTerms(params: URLSearchParams): Term[] {
  const fields = (params.get("search_field") ?? "").split(",");
  return (params.get("search") ?? "")
    .split("\n")
    .flatMap((text, at) => (text ? [[fields[at] ?? "", text] as Term] : []));
}

export const writeTerms = (terms: Term[]) => ({
  search: terms.map(([, text]) => text).join("\n") || undefined,
  search_field: terms.some(([field]) => field)
    ? terms.map(([field]) => field).join(",")
    : undefined,
});
