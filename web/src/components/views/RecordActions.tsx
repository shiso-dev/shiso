import { useId } from "react";
import { createPortal } from "react-dom";
import {
  Button,
  Menu,
  MenuItem,
  MenuTrigger,
  Text,
} from "react-aria-components";
import { Popover } from "../ui/Popover";
import type { RecordData, ViewNode } from "../../lib/view-types";
import { Icon } from "./Icon";
import styles from "./Views.module.css";
import { useRecordFrameHost } from "../PageFrame";
export function RecordActions({
  nodes,
  record,
  run,
}: {
  nodes: ViewNode[];
  record: RecordData;
  run: (verb: string) => void;
}) {
  const reasonId = useId();
  const host = useRecordFrameHost("actions");
  const items = nodes.filter((node) => record.actions?.[node.action ?? ""]);
  if (!host || !items.length) return null;
  return createPortal(
    <MenuTrigger>
      <Button className={styles.iconButton} aria-label="Record actions">
        <Icon name="gear" />
      </Button>
      <Popover className={styles.popover}>
        <Menu
          aria-label="Record actions"
          onAction={(key) => {
            if (record.actions?.[String(key)]?.allowed) run(String(key));
          }}
        >
          {items.map((node) => {
            const state = record.actions![node.action ?? ""];
            return (
              <MenuItem
                key={node.key}
                id={node.action}
                textValue={node.action === "delete" ? "Delete" : node.label}
                render={(props) =>
                  "href" in props ? (
                    <a {...props} aria-disabled={!state.allowed} />
                  ) : (
                    <div {...props} aria-disabled={!state.allowed} />
                  )
                }
                shouldCloseOnSelect={state.allowed}
                className={styles.menuItem}
              >
                <Text slot="label">
                  {node.action === "delete" ? "Delete" : node.label}
                </Text>
                {!state.allowed && (
                  <Text
                    slot="description"
                    id={`${reasonId}-${node.key}`}
                    className={styles.menuDescription}
                  >
                    {state.reason ?? "This action is not available."}
                  </Text>
                )}
              </MenuItem>
            );
          })}
        </Menu>
      </Popover>
    </MenuTrigger>,
    host,
  );
}
