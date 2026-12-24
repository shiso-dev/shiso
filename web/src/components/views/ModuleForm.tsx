import { useId } from "react";
import { fields, object, Status, text, type FieldProps } from "./Fields";
import styles from "./Views.module.css";

/** The module's icon (when it has one), its summary and its state, beside the title: Odoo's module form. */
function ModuleHeader({ record, node }: FieldProps) {
  const icon = text(record.icon_url);
  return (
    <div className={styles.moduleHeader}>
      {icon && <img src={icon} alt={`${text(record.name)} icon`} />}
      <span className={styles.sr}>{text(record.name)}</span>
      <span>{text(record.summary)}</span>
      <Status
        value={record.state_label}
        look={node.looks?.[text(record.state_label)]}
      />
    </div>
  );
}

/** Permission changes as chips (the permission's label only), one group per permission group. */
export function PermissionChips({
  value,
  node,
}: {
  value: unknown;
  node: { label?: string };
}) {
  const rows = Array.isArray(value) ? value.map(object) : [];
  const groups = [...new Set(rows.map((row) => text(row.group)))];
  const id = useId();
  if (rows.length === 0) return null;
  return (
    <section className={styles.chipGroups}>
      <h3>{node.label}</h3>
      {groups.map((group, index) => (
        <div key={group} role="group" aria-labelledby={`${id}-${index}`}>
          <span id={`${id}-${index}`} className={styles.groupName}>
            {group}
          </span>
          <ul className={styles.chipList}>
            {rows
              .filter((row) => text(row.group) === group)
              .map((row) => (
                <li key={text(row.change)} className={styles.chip}>
                  {text(row.change)}
                </li>
              ))}
          </ul>
        </div>
      ))}
    </section>
  );
}

/** Models, menus or controllers: the readable label, with the technical name on hover. */
function LabelList({ value, node }: FieldProps) {
  const rows = Array.isArray(value) ? value.map(object) : [];
  return (
    <section className={styles.chipGroups}>
      <h3>{node.label}</h3>
      <ul className={styles.chipList}>
        {rows.map((row) => (
          <li
            key={text(row.name)}
            className={styles.chip}
            title={text(row.name)}
          >
            {text(row.label)}
          </li>
        ))}
      </ul>
    </section>
  );
}

fields.add("module_header", ModuleHeader);
fields.add("permission_chips", PermissionChips);
fields.add("label_list", LabelList);
