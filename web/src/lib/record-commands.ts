import { GROUP_RECORD, type Command } from "./commands";
import type { RecordData, ViewNode } from "./view-types";

// Kept apart from commands.ts: only the record page needs it, so the first screen does not.
function actionNodes(node: ViewNode): ViewNode[] {
  return [node, ...(node.children ?? []).flatMap(actionNodes)].filter(
    (item) => item.action && item.label,
  );
}

/** The record's actions that the server says are allowed. A refused action is never listed. */
export function recordCommands(
  form: ViewNode,
  record: RecordData,
  run: (verb: string) => void,
): Command[] {
  const seen = new Set<string>();
  return actionNodes(form).flatMap((node) => {
    const verb = node.action!;
    if (!record.actions?.[verb]?.allowed || seen.has(verb)) return [];
    seen.add(verb);
    return [
      {
        id: `record:${verb}`,
        group: GROUP_RECORD,
        label: verb === "delete" ? "Delete" : node.label,
        run: () => run(verb),
      },
    ];
  });
}
