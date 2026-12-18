import { Checkbox } from "react-aria-components";
import type { Affected, Plan, Related } from "../../lib/adoption";
import type { RecordData } from "../../lib/view-types";
import { Status, text } from "./Fields";
import styles from "./Views.module.css";

interface RelatedProps {
  related: Related[];
  checked: Set<number>;
  toggle: (id: number) => void;
  loading: boolean;
  failed: boolean;
}
export function FoundStep({
  rows,
  ...props
}: RelatedProps & { rows: RecordData[] }) {
  return (
    <>
      <p>These items are adopted together.</p>
      <ul className={styles.stepList}>
        {rows.map((row) => (
          <li key={String(row.id)}>
            <strong>{text(row.name)}</strong>
            <span className={styles.muted}>
              {" "}
              {text(row.kind_label)}
              {row.host_name ? ` on ${text(row.host_name)}` : ""}
            </span>
          </li>
        ))}
      </ul>
      <RelatedItems {...props} />
    </>
  );
}
/** What belongs with the chosen items, pre-checked, for the guided steps that pick them. */
export function RelatedItems({
  related,
  checked,
  toggle,
  loading,
  failed,
}: RelatedProps) {
  return (
    <>
      {loading && <p role="status">Looking for related items…</p>}
      {failed && (
        <p role="alert" className={styles.notice}>
          Could not look for related items. You can still continue.
        </p>
      )}
      {related.length > 0 && (
        <>
          <p>These belong with them. Untick any you want to leave out.</p>
          <ul className={styles.stepList}>
            {related.map((item) => (
              <li key={item.id}>
                <Checkbox
                  className={styles.choiceItem}
                  isSelected={checked.has(item.id)}
                  onChange={() => toggle(item.id)}
                >
                  <span className={styles.checkbox} aria-hidden="true" />
                  <strong>{item.name}</strong>
                  <span className={styles.muted}> {item.note}</span>
                </Checkbox>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}

function Shared({ item }: { item: Affected }) {
  return (
    <li>
      <strong>{item.name}</strong>
      <span className={styles.muted}>
        {" "}
        {item.kind_label}
        {item.host_name ? ` on ${item.host_name}` : ""}
      </span>
      <div>
        <Status value={item.isolation_label} />
        {item.members.length > 1 && (
          <span className={styles.muted}>
            {" "}
            Used by {item.members.map((member) => member.name).join(", ")}
          </span>
        )}
      </div>
    </li>
  );
}

/** The environment as people name it: the project first, unless its name says so already. */
function environmentName(environment: NonNullable<Plan["environment"]>) {
  return environment.name.startsWith(`${environment.project_name} / `)
    ? environment.name
    : `${environment.project_name} / ${environment.name}`;
}
export function SeparationStep({
  plan,
  loading,
  acknowledged,
  acknowledge,
}: {
  plan: Plan | undefined;
  loading: boolean;
  acknowledged: boolean;
  acknowledge: (value: boolean) => void;
}) {
  if (!plan)
    return loading ? (
      <p role="status">Checking how these would be separated…</p>
    ) : null;
  return (
    <>
      {plan.environment && (
        <p>
          They go into <strong>{environmentName(plan.environment)}</strong>
          {plan.environment.created ? ", which is created with them" : ""}.
        </p>
      )}
      {plan.affected.length === 0 ? (
        <p>No Odoo service or PostgreSQL server is affected.</p>
      ) : (
        <ul className={styles.stepList}>
          {plan.affected.map((item) => (
            <Shared key={item.id} item={item} />
          ))}
        </ul>
      )}
      {plan.blocked && (
        <p role="alert" className={styles.notice}>
          {plan.blocked}
        </p>
      )}
      {plan.needs_separation && !plan.blocked && (
        <>
          <p>
            The layout stays as it is and is read-only until it is separated.
          </p>
          <Checkbox
            className={styles.choiceItem}
            isSelected={acknowledged}
            onChange={acknowledge}
          >
            <span className={styles.checkbox} aria-hidden="true" />I understand
            this layout needs separation
          </Checkbox>
        </>
      )}
    </>
  );
}
