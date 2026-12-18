import { Link } from "@tanstack/react-router";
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
    <Link
      to={`/hosts/${text(resource.host)}`}
      search={{ view: "workspace", child: text(resource.id) }}
    >
      {children}
    </Link>
  );
}
function EnvironmentSummary({ value }: FieldProps) {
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
            {runtime.id ? (
              <ResourceLink resource={runtime}>
                {text(runtime.name)}
              </ResourceLink>
            ) : (
              "Odoo"
            )}{" "}
            · {known || "No version yet"}
          </>
        ) : (
          "Not managed yet"
        )}
      </dd>
      {runtime.host_name != null && (
        <>
          <dt>Host</dt>
          <dd>
            <Link to={`/hosts/${text(runtime.host)}`}>
              {text(runtime.host_name)}
            </Link>
          </dd>
        </>
      )}
      {databases.length > 0 && (
        <>
          <dt>Databases</dt>
          <dd>
            {databases.map((item, index) => {
              const database = object(item);
              return (
                <span key={text(database.id)}>
                  {index > 0 && ", "}
                  <ResourceLink resource={database}>
                    {text(database.name)}
                  </ResourceLink>
                </span>
              );
            })}
          </dd>
        </>
      )}
      <dt>Latest operation</dt>
      <dd>
        {operation.id ? (
          <>
            <Link to={`/operations/${text(operation.id)}`}>
              {text(operation.summary)}
            </Link>{" "}
            <Status value={operation.status} />
          </>
        ) : (
          "No operations yet"
        )}
      </dd>
    </dl>
  );
}
fields.add("environment_summary", EnvironmentSummary);
