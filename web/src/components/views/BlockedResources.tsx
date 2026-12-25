import { lazy, Suspense, useState } from "react";
import { Button } from "../ui/Button";
import { FieldHelp } from "../ui/FieldHelp";
import type { RecordData } from "../../lib/view-types";
import { fields, object, text } from "./Fields";
import { later } from "../../lib/error-routing";

const ReconcileDialog = lazy(
  later(() =>
    import("./OperationDialogs").then((module) => ({
      default: module.ReconcileDialog,
    })),
  ),
);

/** The resources an operation held that wait for an administrator, each with its Reconcile. The
 * dialog loads when it is opened, so the operation list pays only for this button. */
export function BlockedResources({ record }: { record: RecordData }) {
  const [open, setOpen] = useState<string | null>(null);
  const list = Array.isArray(record.blocked_resources)
    ? record.blocked_resources.map(String)
    : [];
  if (!list.length) return null;
  const targets = Array.isArray(record.targets) ? record.targets : [];
  const nameOf = (resource: string) => {
    const [type, id] = resource.split(":");
    const found = targets
      .map(object)
      .find((target) => target.type === type && text(target.id) === id);
    return (
      text(found?.name) || `${type[0].toUpperCase()}${type.slice(1)} ${id}`
    );
  };
  const state = object(object(record.actions).reconcile);
  return (
    <>
      <ul>
        {list.map((resource) => (
          <li key={resource}>
            {nameOf(resource)}{" "}
            {!state.hidden && (
              <Button
                isDisabled={state.allowed === false}
                onPress={() => setOpen(resource)}
              >
                Reconcile
              </Button>
            )}
            {!state.hidden && state.allowed === false && (
              <FieldHelp>{text(state.reason)}</FieldHelp>
            )}
          </li>
        ))}
      </ul>
      {open && (
        <Suspense fallback={null}>
          <ReconcileDialog
            resource={open}
            name={nameOf(open)}
            close={() => setOpen(null)}
          />
        </Suspense>
      )}
    </>
  );
}
fields.add("blocked_resources", ({ record }) => (
  <BlockedResources record={record} />
));
