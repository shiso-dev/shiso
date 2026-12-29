import { reportError } from "../../lib/error-routing";
import { useState } from "react";
import { Button, Checkbox, Dialog, Heading } from "react-aria-components";
import { Popover } from "../ui/Popover";
import { writeJSON } from "../../api/client";
import { optimistic } from "../../lib/optimistic";
import { notifyUndo } from "../../lib/notifications";
import { useServices } from "../../lib/services";
import { columnsQuery } from "../../lib/view-data";
import type { ViewNode } from "../../lib/view-types";
import styles from "./Views.module.css";

export default function ColumnChooser({
  model,
  columns,
  selected,
}: {
  model: string;
  columns: ViewNode[];
  selected: string[];
  /** Makes it a window to `later`: closed, not drawn, when it arrives over writing. */
  close?: () => void;
}) {
  const { queryClient, startData } = useServices();
  const [pending, setPending] = useState(false);
  async function save(keys?: string[]) {
    if (pending) return;
    setPending(true);
    try {
      const send = () =>
        writeJSON<{ columns: string[] }>(
          `/api/v1/view-preferences/${encodeURIComponent(model)}`,
          keys ? "PATCH" : "DELETE",
          startData.csrf_token,
          keys ? { columns: keys } : undefined,
        );
      // A choice shows at once; a reset has no known answer until the server gives the defaults.
      if (keys)
        await optimistic(queryClient, columnsQuery(model).queryKey, {
          apply: () => ({ columns: keys }),
          send,
          settle: (value) => value,
        });
      else {
        queryClient.setQueryData(columnsQuery(model).queryKey, await send());
        // A reset is undone with a second request that puts the columns back (no confirmation).
        notifyUndo("Columns reset.", { undo: () => void save(selected) });
      }
    } catch (error) {
      reportError(error);
    } finally {
      setPending(false);
    }
  }
  return (
    <Popover className={`${styles.popover} ${styles.toolsPopover}`}>
      <Dialog aria-label="Choose columns" className={styles.listTools}>
        <Heading slot="title">Choose columns</Heading>
        <p className={styles.muted}>
          These choices are saved for you. Keep at least one column visible.
        </p>
        <ul className={styles.savedFilters}>
          {columns.map((column) => {
            const key = column.key;
            const index = selected.indexOf(key);
            return (
              <li key={key} className={styles.columnChoice}>
                <Checkbox
                  isSelected={index >= 0}
                  isDisabled={selected.length === 1 && index === 0}
                  aria-disabled={
                    pending || (selected.length === 1 && index === 0)
                  }
                  onChange={(checked) =>
                    void save(
                      columns
                        .filter((item) =>
                          item.key === key
                            ? checked
                            : selected.includes(item.key),
                        )
                        .map((item) => item.key),
                    )
                  }
                >
                  <span className={styles.checkbox} aria-hidden="true" />
                  {column.label}
                </Checkbox>
              </li>
            );
          })}
        </ul>
        <Button
          className={styles.button}
          aria-disabled={pending}
          onPress={() => void save()}
        >
          Reset columns
        </Button>
      </Dialog>
    </Popover>
  );
}
