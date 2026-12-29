import { lazy, Suspense, useState } from "react";
import { Button, DialogTrigger } from "react-aria-components";
import type { ViewNode } from "../../lib/view-types";
import { Icon } from "./Icon";
import styles from "./Views.module.css";
import { later } from "../../lib/error-routing";
const ColumnChooser = lazy(later(() => import("./ColumnChooser")));
export function ColumnOptions({
  model,
  columns,
  selected,
}: {
  model: string;
  columns: ViewNode[];
  selected: string[];
}) {
  const [open, setOpen] = useState(false);
  return (
    <DialogTrigger isOpen={open} onOpenChange={setOpen}>
      <Button
        className={styles.iconButton}
        aria-label="Optional columns"
        onKeyDown={(event) => event.stopPropagation()}
        onClick={(event) => event.stopPropagation()}
      >
        <Icon name="sliders" />
      </Button>
      {open && (
        <Suspense fallback={null}>
          <ColumnChooser
            model={model}
            columns={columns}
            selected={selected}
            close={() => setOpen(false)}
          />
        </Suspense>
      )}
    </DialogTrigger>
  );
}
