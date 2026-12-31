import { Fragment } from "react";
import type { Look } from "../../lib/view-types";
import { RecordLink } from "./RecordLink";
import { fields, object, Status, text, type FieldProps } from "./Fields";
import styles from "./Views.module.css";

/** A resource opens in its server's workspace; whoever may not open servers gets its name. */
function ResourceLink({
  resource,
  children,
}: {
  resource: Record<string, unknown>;
  children: string;
}) {
  return resource.host == null ? (
    children
  ) : (
    <RecordLink
      to={`/hosts/${text(resource.host)}?view=workspace&child=${text(resource.id)}`}
      label={children}
    />
  );
}
function EnvironmentSummary({ value, record }: FieldProps) {
  const summary = object(value);
  const runtime = object(summary.runtime);
  const operation = object(summary.latest_operation);
  // only what is known: an unknown version or edition is left out, never written as a word
  const known = [runtime.version, runtime.edition]
    .map(text)
    .filter((word) => word && word !== "unknown")
    .join(" ");
  const databases = Array.isArray(summary.databases) ? summary.databases : [];
  return (
    <dl className={styles.kv}>
      <dt>Runtime</dt>
      <dd>
        {runtime.version ? (
          <>
            {runtime.id ? text(runtime.name) : "Odoo"} ·{" "}
            {known || "No version yet"}
          </>
        ) : (
          "Not managed yet"
        )}
      </dd>
      {databases.length > 0 && (
        <>
          <dt>Databases</dt>
          <dd>
            {databases.map((item, index) => {
              const database = object(item);
              return (
                <Fragment key={text(database.id)}>
                  <span>
                    <ResourceLink resource={database}>
                      {text(database.name)}
                    </ResourceLink>
                    {index < databases.length - 1 && ","}
                  </span>{" "}
                </Fragment>
              );
            })}
          </dd>
        </>
      )}
      {/* none, or none that this person may open: the two cannot be told apart, so neither is said */}
      {/* the one that "Server setup" links to already is not linked twice */}
      {Boolean(operation.id) &&
        operation.id !== record.server_setup_operation && (
          <>
            <dt>Latest operation</dt>
            <dd>
              <RecordLink
                to={`/operations/${text(operation.id)}`}
                label={text(operation.summary)}
              />{" "}
              <Status
                value={operation.status}
                look={operation.status_look as Look | undefined}
              />
            </dd>
          </>
        )}
    </dl>
  );
}
fields.add("environment_summary", EnvironmentSummary);
