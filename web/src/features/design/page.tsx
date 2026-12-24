import { Fragment } from "react";
import { useServices } from "../../lib/services";
import type { RecordForm } from "../../lib/use-record-form";
import type { InputSchema, ViewNode } from "../../lib/view-types";
import { NotFound } from "../../components/NotFound";
import { useFoldedTitle } from "../../components/PageFrame";
import { MenuDropdown } from "../../components/MenuDropdown";
import { Button, type ButtonKind } from "../../components/ui/Button";
import { Status } from "../../components/views/Fields";
import {
  FieldGroup,
  FieldInput,
  FieldRow,
  InputLabel,
} from "../../components/views/FieldInput";
import views from "../../components/views/Views.module.css";
import styles from "./page.module.css";

/** Every button type, as the mock lists them: [type, label, icon, past-tense label]. */
const TYPES: [ButtonKind, string, string | undefined, string][] = [
  ["primary", "Adopt", "download", "Adopted"],
  ["secondary", "Scan", "radar", "Scanned"],
  ["ghost", "Cancel", undefined, "Canceled"],
  ["danger", "Revoke", "shield-off", "Revoked"],
  ["danger-soft", "Remove", "trash-2", "Removed"],
  ["link", "Copy link", undefined, "Copied"],
];
const STATES = ["Default", "Hover", "Focus", "Disabled", "Loading", "Done"];

const text: InputSchema = { type: "text", required: false };
const field = (
  name: string,
  label: string,
  input: Partial<InputSchema> = {},
): ViewNode => ({
  type: "field",
  key: name,
  label,
  field: name,
  input: { ...text, ...input },
});
const CHOOSE_A_STAGE: InputSchema = {
  type: "select",
  required: true,
  choices: [{ value: "production", label: "Production" }],
};

/** The field cases of the mock: [caption, node, value, state]. `force` marks a case that
 * shows the focused look; the capture script forces :focus on it. */
const CASES: {
  caption: string;
  node: ViewNode;
  value?: string;
  error?: string;
  issue?: string;
  readOnly?: boolean;
  placeholder?: string;
  force?: "focus";
}[] = [
  {
    caption: "Default",
    node: field("name", "Server name"),
    placeholder: "e.g. alpha-host",
  },
  {
    caption: "Selected (focused)",
    node: field("sel", "Server name"),
    value: "alpha-host",
    force: "focus",
  },
  {
    caption: "Read-only",
    node: field("ro", "Agent version"),
    value: "0.1.0",
    readOnly: true,
  },
  {
    caption: "Mandatory",
    node: field("project", "Project", { required: true }),
    placeholder: "Choose a project",
  },
  {
    caption: "Error",
    node: field("db", "Database"),
    value: "gamma prod",
    error: "Use letters, digits and _ only.",
  },
  {
    caption: "Issue (warning)",
    node: field("ver", "Odoo version"),
    value: "17.0",
    issue: "Seen 3 hours ago; may be stale.",
  },
  {
    caption: "Mandatory + selected",
    node: field("env", "Environment", { required: true }),
    value: "beta_prod",
    force: "focus",
  },
  {
    caption: "Mandatory + error",
    node: field("stage", "Stage", CHOOSE_A_STAGE),
    error: "A stage is needed.",
  },
  {
    caption: "Read-only + issue",
    node: field("beat", "Last heartbeat"),
    value: "2 h ago",
    issue: "The agent is offline.",
    readOnly: true,
  },
  {
    caption: "Mandatory + issue",
    node: field("loc", "Location", { required: true }),
    value: "Muscat",
    issue: "Differs from the provider's region.",
  },
];

function stubForm(
  value: string | undefined,
  error: string | undefined,
  name: string,
) {
  return {
    prefix: "components",
    values: { [name]: value ?? "" },
    errors: { fields: error ? { [name]: [error] } : {}, alert: [] },
    rawErrors: {},
    pending: false,
    set: () => undefined,
  } as unknown as RecordForm;
}

export default function ComponentsPage() {
  const services = useServices();
  const allowed = services.startData.authority.is_administrator;
  useFoldedTitle(allowed ? "Components" : null);
  if (!allowed) return <NotFound />;
  return (
    <div className={styles.page}>
      <section>
        <h2>Buttons</h2>
        <p className={views.muted}>
          Every type in every state, drawn by the same rules. Hover the Hover
          column to feel it.
        </p>
        <div
          className={`${views.card} ${styles.grid}`}
          role="group"
          aria-label="Buttons"
        >
          <span className={styles.colHead} />
          {STATES.map((state) => (
            <strong key={state} className={`${styles.head} ${styles.colHead}`}>
              {state}
            </strong>
          ))}
          {TYPES.map(([kind, label, icon, past]) => (
            <Fragment key={kind}>
              <span className={`${styles.head} ${styles.rowHead}`}>{kind}</span>
              {STATES.map((state) => (
                <span
                  key={state}
                  className={styles.cell}
                  data-column={state.toLowerCase()}
                >
                  <small className={styles.stateName}>{state}</small>
                  <Button
                    kind={kind}
                    icon={state === "Done" ? undefined : icon}
                    isDisabled={state === "Disabled"}
                    loading={state === "Loading"}
                    done={state === "Done"}
                    keepDone
                    doneLabel={past}
                  >
                    {label}
                  </Button>
                </span>
              ))}
            </Fragment>
          ))}
        </div>
      </section>
      <section>
        <h2>Fields</h2>
        <p className={views.muted}>
          Odoo behaviour: an underline, no box. The dot after a label marks a
          mandatory field.
        </p>
        <div className={`${views.card} ${styles.fields}`}>
          {CASES.map(
            ({
              caption,
              node,
              value,
              error,
              issue,
              readOnly,
              placeholder,
              force,
            }) => {
              const form = stubForm(value, error, node.field!);
              return (
                <div
                  key={caption}
                  className={styles.case}
                  data-force={force}
                  data-block
                >
                  <small>{caption}</small>
                  <FieldGroup>
                    <FieldRow
                      label={<InputLabel node={node} form={form} />}
                      field={false}
                    >
                      <FieldInput
                        node={node}
                        form={form}
                        issue={issue}
                        placeholder={placeholder}
                        readOnly={readOnly}
                      />
                    </FieldRow>
                  </FieldGroup>
                </div>
              );
            },
          )}
        </div>
      </section>
      <section>
        <h2>Status</h2>
        <div className={`${views.card} ${styles.row}`}>
          <Status
            value="Own Odoo service"
            look={{ label: "Own Odoo service", tone: "success", icon: "check" }}
          />
          <Status value="Not known yet" look={undefined} />
          <Status
            value="Needs separation"
            look={{ label: "Needs separation", tone: "danger", icon: "cross" }}
          />
        </div>
      </section>
      <section>
        <h2>Menu</h2>
        <div className={`${views.card} ${styles.row}`}>
          <MenuDropdown
            label="Menu with a submenu"
            trigger="Open menu"
            triggerClass={views.button}
            items={[
              { key: "first", label: "First item" },
              {
                key: "more",
                label: "More options",
                children: [
                  { key: "one", label: "Sub item one" },
                  { key: "two", label: "Sub item two" },
                ],
              },
              { key: "second", label: "Second item" },
              { key: "third", label: "Third item" },
            ]}
          />
        </div>
      </section>
      <section>
        <h2>Elevation</h2>
        <p className={views.muted}>
          Three shadows: resting cards, menus and popovers, dialogs.
        </p>
        <div className={styles.row}>
          {[
            ["Flat", "none"],
            ["1 · Card", "var(--shadow-card)"],
            ["2 · Menu", "var(--shadow-popover)"],
            ["3 · Dialog", "var(--shadow-dialog)"],
          ].map(([name, shadow]) => (
            <div
              key={name}
              className={styles.elevation}
              style={{ boxShadow: shadow }}
            >
              {name}
            </div>
          ))}
        </div>
      </section>
      <section>
        <h2>Type</h2>
        <div className={`${views.card} ${styles.type}`}>
          <div className={styles.pageTitle}>
            Page title · IBM Plex Sans 20/600
          </div>
          <div className={styles.sectionTitle}>
            Section and dialog title 16/600
          </div>
          <div>Body 13.5/400, the text people read all day.</div>
          <div className={views.muted}>
            Secondary 12/400 for labels, ages and hints.
          </div>
          <div className={styles.mono}>
            IBM Plex Mono for paths and names: /srv/odoo/filestore/gamma_prod
          </div>
        </div>
      </section>
    </div>
  );
}
