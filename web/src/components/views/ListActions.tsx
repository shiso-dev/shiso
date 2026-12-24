import { reportError } from "../../lib/error-routing";
import { useState } from "react";
import { useServices } from "../../lib/services";
import { MenuDropdown } from "../MenuDropdown";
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
  const limit = useServices().startData.export_row_limit;
  async function exportRows() {
    setPending(true);
    try {
      const { exportCSV } = await import("./export-csv");
      notify(await exportCSV(model, params));
    } catch (error) {
      reportError(error);
    } finally {
      setPending(false);
    }
  }
  return (
    <MenuDropdown
      label="List actions"
      trigger={<Icon name="gear" />}
      triggerClass={styles.iconButton}
      items={[
        {
          key: "export",
          label: "Export all matching rows",
          description: `Up to ${limit.toLocaleString("en-US")} rows`,
          disabled: pending,
          onAction: () => void exportRows(),
        },
      ]}
    />
  );
}
