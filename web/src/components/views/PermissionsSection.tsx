import { useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Select } from "../ui/Select";
import { reportError } from "../../lib/error-routing";
import { useServices } from "../../lib/services";
import { notify } from "../Toasts";
import { object, text, type FieldProps } from "./Fields";
import styles from "./Views.module.css";
import layout from "./PermissionsSection.module.css";
import { FieldGroup, FieldRow, LabelUnit } from "./FieldInput";
import { modelRoute, recordPath } from "../../api/model-path";

const SAME = "same";

const choicesOf = (row: Record<string, unknown>) =>
  (Array.isArray(row.choices) ? row.choices : []).map((choice) => ({
    value: text(object(choice).value),
    label: text(object(choice).label),
    description: text(object(choice).description) || undefined,
  }));
const levelName = (row: Record<string, unknown>, level: string) =>
  choicesOf(row).find((choice) => choice.value === level)?.label ?? level;

/** A person's permissions: per permission a Select with "Same as role" first (the server sends the
 * choices, their meanings and the help), the role's level beside it. Several access lines have one
 * table of their own below, a column per client or project. Set and clear go through the per-person permission route. */
export default function PermissionsSection({ value, record }: FieldProps) {
  const { data } = useServices();
  const queryClient = useQueryClient();
  const pending = useRef(new Set<string>());
  const [busy, setBusy] = useState<string | null>(null);
  if (String(record.id) === "new" || !Array.isArray(value))
    return (
      <div>
        <h2>Permissions</h2>
        <p className={styles.muted}>Save the person to give access.</p>
      </div>
    );
  const rows = value.map(object);
  const where = new Map(
    (Array.isArray(record.grants) ? record.grants : []).map((grant) => {
      const g = object(grant);
      const scope = text(g.scope_label);
      return [
        text(g.id),
        scope === "Everything"
          ? text(g.role_name)
          : g.only_added === true
            ? `${text(g.role_name)}, ${scope.toLowerCase()}`
            : `${text(g.role_name)} on ${scope}`,
      ];
    }),
  );
  const state = object(object(record.actions).set_permission);
  const refused = state.allowed !== true;
  if (rows.length > 0 && !Array.isArray(rows[0].lines)) return null;
  if (rows.every((row) => (row.lines as unknown[]).length === 0))
    return (
      <p className={styles.muted}>
        Permissions apply once this person has access.
      </p>
    );

  async function change(capability: string, next: string) {
    if (pending.current.has(capability)) return;
    pending.current.add(capability);
    setBusy(capability);
    const path = recordPath(
      modelRoute("accounts.user"),
      text(record.id),
      next === SAME ? "clear_permission" : "set_permission",
    );
    try {
      await data.write(
        path,
        "POST",
        next === SAME ? { capability } : { capability, level: next },
      );
      await queryClient.invalidateQueries({
        predicate: (query) => query.queryKey[0] !== "views",
      });
      notify("Permission saved.");
    } catch (failure) {
      reportError(failure);
    } finally {
      pending.current.delete(capability);
      setBusy(null);
    }
  }
  // One access line is named once under the title; several are the columns of the table below.
  const first = (rows[0]?.lines as unknown[]).map(object);
  const single = first.length === 1;
  const groups = [...new Set(rows.map((row) => text(row.group)))];
  return (
    <div>
      <h2>Permissions</h2>
      {single && (
        <p className={styles.muted}>
          From {where.get(text(first[0].grant)) ?? text(first[0].role)}
        </p>
      )}
      {refused && !state.hidden && (
        <p className={styles.muted}>
          {text(state.reason) || "These permissions cannot be changed."}
        </p>
      )}
      <div className={styles.groups} data-grid>
        {[0, 1].map(
          (side) =>
            groups.some((_, index) => index % 2 === side) && (
              <div key={side} className={styles.column}>
                {groups.map(
                  (group, index) =>
                    index % 2 === side && (
                      <section
                        key={group}
                        aria-label={group}
                        style={{ order: index }}
                      >
                        <h3 className={layout.heading}>{group}</h3>
                        <FieldGroup>
                          {rows
                            .filter((row) => text(row.group) === group)
                            .map((row) => {
                              const capability = text(row.capability);
                              const label = text(row.label);
                              const choices = choicesOf(row);
                              const only = single
                                ? object((row.lines as unknown[])[0])
                                : {};
                              const role = text(only.role_level);
                              const lost = text(only.reason);
                              // stored on the person, not counting now
                              const waiting = row.differs
                                ? ""
                                : text(row.override);
                              return (
                                <FieldRow
                                  key={capability}
                                  label={
                                    <LabelUnit
                                      label={label}
                                      htmlFor={`permission-${capability}`}
                                      help={text(row.help)}
                                    />
                                  }
                                >
                                  <div className={layout.level}>
                                    <Select
                                      id={`permission-${capability}`}
                                      label={label}
                                      value={
                                        row.differs ? text(row.override) : SAME
                                      }
                                      options={choices}
                                      disabled={refused || busy === capability}
                                      onChange={(next) =>
                                        void change(capability, next)
                                      }
                                    />
                                    {single && (
                                      <span className={styles.muted}>
                                        Role: {levelName(row, role)}
                                      </span>
                                    )}
                                    {lost && (
                                      <span
                                        className={`${styles.muted} ${layout.waiting}`}
                                      >
                                        {`${levelName(row, text(only.effective_level))}. ${lost}`}
                                      </span>
                                    )}
                                    {waiting && (
                                      <span
                                        className={`${styles.muted} ${layout.waiting}`}
                                      >
                                        Set on this person:{" "}
                                        {levelName(row, waiting)}. Applies again
                                        without the Administrator role.
                                      </span>
                                    )}
                                  </div>
                                </FieldRow>
                              );
                            })}
                        </FieldGroup>
                      </section>
                    ),
                )}
              </div>
            ),
        )}
      </div>
      {!single && (
        <section className={layout.scopes}>
          <h3 id="permission-scopes" className={layout.heading}>
            Level by client and project
          </h3>
          <div
            role="region"
            aria-labelledby="permission-scopes"
            tabIndex={0}
            className={layout.scroll}
          >
            <table className={layout.levelTable}>
              <thead>
                <tr>
                  <th scope="col">Permission</th>
                  {first.map((line) => (
                    <th key={text(line.grant)} scope="col">
                      {where.get(text(line.grant)) ?? text(line.role)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={text(row.capability)}>
                    <th scope="row">{text(row.label)}</th>
                    {(row.lines as unknown[]).map(object).map((line) => {
                      // a level that waits is said once, in its row above
                      const level = text(
                        row.override && !row.differs && !line.reason
                          ? line.role_level
                          : line.effective_level,
                      );
                      return (
                        <td key={text(line.grant)}>
                          {levelName(row, level)}
                          {level !== line.role_level && (
                            <span className={styles.muted}>
                              {" "}
                              (role: {levelName(row, text(line.role_level))})
                            </span>
                          )}
                          {text(line.reason) && (
                            <span className={styles.muted}>
                              {" "}
                              {text(line.reason)}
                            </span>
                          )}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}
