import { createPortal } from "react-dom";
import type { RecordData, ViewNode } from "../../lib/view-types";
import { Icon } from "./Icon";
import styles from "./Views.module.css";
import { useRecordFrameHost } from "../PageFrame";
import { MenuDropdown } from "../MenuDropdown";
export function RecordActions({
  nodes,
  record,
  run,
}: {
  nodes: ViewNode[];
  record: RecordData;
  run: (verb: string) => void;
}) {
  const host = useRecordFrameHost("actions");
  const items = nodes.filter((node) => {
    const state = record.actions?.[node.action ?? ""];
    return state && !state.hidden;
  });
  if (!host || !items.length) return null;
  return createPortal(
    <MenuDropdown
      label="Record actions"
      trigger={<Icon name="gear" />}
      triggerClass={styles.iconButton}
      items={items.map((node) => {
        const verb = node.action ?? "";
        const state = record.actions![verb];
        return {
          key: verb,
          label: node.label,
          description: state.allowed
            ? undefined
            : (state.reason ?? "This action is not available."),
          disabled: !state.allowed,
          onAction: () => run(verb),
        };
      })}
    />,
    host,
  );
}
