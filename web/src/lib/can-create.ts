import type { ViewMetadata, ViewNode } from "./view-types";

function hasInputs(node: ViewNode): boolean {
  return Boolean(node.input || node.children?.some(hasInputs));
}
/** The server's list-level create rule: the list's primary button, a record's New and the
 * command menu's Create share it. Kept out of CreateButton so the first screen need not load that. */
export function canCreate(metadata: ViewMetadata) {
  return metadata.create.allowed && hasInputs(metadata.form);
}
