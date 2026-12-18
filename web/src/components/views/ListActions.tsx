import { reportError } from "../../lib/error-routing";
import { useState } from "react";
import {
  Button,
  Menu,
  MenuItem,
  MenuTrigger,
  Text,
} from "react-aria-components";
import { Popover } from "../ui/Popover";
import { notify } from "../Toasts";
import { Icon } from "./Icon";
import styles from "./Views.module.css";
export function ListActions({
  model,
  params,
}: {
  model: string;
  params: URLSearchParams;
}) {
  const [pending, setPending] = useState(false);
  return (
    <MenuTrigger>
      <Button className={styles.iconButton} aria-label="List actions">
        <Icon name="gear" />
      </Button>
      <Popover className={styles.popover}>
        <Menu
          aria-label="List actions"
          onAction={async () => {
            if (pending) return;
            setPending(true);
            try {
              const { exportCSV } = await import("./export-csv");
              notify(await exportCSV(model, params));
            } catch (error) {
              reportError(error);
            } finally {
              setPending(false);
            }
          }}
        >
          <MenuItem
            id="export"
            textValue="Export all matching rows"
            className={styles.menuItem}
            isDisabled={pending}
          >
            <Text slot="label">Export all matching rows</Text>
            <Text slot="description" className={styles.menuDescription}>
              Up to the export row limit
            </Text>
          </MenuItem>
        </Menu>
      </Popover>
    </MenuTrigger>
  );
}
