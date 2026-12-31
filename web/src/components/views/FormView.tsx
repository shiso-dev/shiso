import { usePageLocation } from "../../lib/use-page-location";
import {
  Fragment,
  Suspense,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { Tab, TabList, TabPanel, Tabs } from "react-aria-components";
import { KeptHeight } from "./KeptHeight";
import { useNavigate } from "@tanstack/react-router";
import { evaluateDomain } from "../../lib/domains";
import { formInputs, type RecordForm } from "../../lib/use-record-form";
import type {
  InputSchema,
  RecordData,
  ViewAction,
  ViewNode,
} from "../../lib/view-types";
import { ActionButton } from "./ActionButton";
import { FieldValue, view_widgets } from "./Fields";
import {
  FieldInput,
  InputLabel,
  inputId,
  inputLabel,
  FieldGroup,
  FieldRow,
  LabelUnit,
} from "./FieldInput";
import { HelpTip } from "../ui/Tooltip";
import { SmartButton } from "./SmartButton";
import { ProgressTracker } from "./ProgressTracker";
import { holdsSettings, OwnValue, settingsIntro } from "./OwnValue";
import { useRecordFrameHost } from "../PageFrame";
import { recordName } from "../../lib/record-name";
import "./EnvironmentSummary";
import "./RelatedRecords";
import "./ProblemLine";
import "./CapabilityTable";
import "./ModuleDescriptionField";
import "./ModuleForm";
import "./AccessLines";
import "./TokenLines";
import "./CopyValue";
import "./CodeBranch";
import styles from "./Views.module.css";

/** One rule for reading, editing and New (decisions 0122, 0223): a field a person may fill in
 * stands in its place, empty or not; what nobody can fill in there has no label without a value. A
 * form leaves out more only by a condition of its own, or when the server did not send it for this
 * person: groups trim the declaration itself, and a saved record lacks the field. New has no row,
 * and no tab, for what only a saved record collects (rule 19). */
function present(
  node: ViewNode,
  record: RecordData,
  form?: RecordForm,
): boolean {
  // While editing, a condition reads what the form holds now, not only what was saved.
  const now = form ? { ...record, ...form.values } : record;
  if (node.visible && !evaluateDomain(node.visible, now)) return false;
  // the tab stands on New too, where it says why it has no fields
  if (node.type === "tab" && holdsSettings(node)) return true;
  if (node.setting) return record.id !== "new";
  if (node.children)
    return node.children.some((child) => present(child, record, form));
  if (!node.field || node.input) return true;
  const saved = record.id !== "new";
  // a block has its own caption, and says itself that it is empty; rows of details do not
  if (saved && node.block && node.widget !== "detail_rows")
    return record[node.field] !== undefined;
  // on New a default counts, and "id" is no value
  const value = !saved && node.field === "id" ? undefined : now[node.field];
  return (!saved && Boolean(node.start)) || filled(value, node);
}
/** Whether something is drawn for a value: no and nought are values, an empty list of links is not. */
function filled(value: unknown, node: ViewNode) {
  if (value == null || value === "") return false;
  return !(
    node.widget === "reference" &&
    Array.isArray(value) &&
    !value.length
  );
}
// The tables that show their own label as a caption.
const CAPTIONED = new Set(["line_table", "capabilities", "detail_rows"]);
/** A group that holds one such table is titled by the table itself: the heading is said once. */
function namesItself(group: ViewNode, record: RecordData, form?: RecordForm) {
  const shown = group.children?.filter((child) => present(child, record, form));
  return shown?.length === 1 && CAPTIONED.has(shown[0].widget ?? "");
}
/** The groups of a form, one beside the other: above the tabs, and inside one. */
function Columns({
  groups,
  children,
}: {
  groups: ViewNode[];
  children: (group: ViewNode) => ReactNode;
}) {
  return (
    <section className={styles.groups} data-grid="form">
      {[0, 1].map(
        (side) =>
          groups.some((_, index) => index % 2 === side) && (
            <div key={side} className={styles.column}>
              {groups.map(
                (group, index) =>
                  index % 2 === side && (
                    <div key={group.key} style={{ order: index }}>
                      {children(group)}
                    </div>
                  ),
              )}
            </div>
          ),
      )}
    </section>
  );
}
function GroupFields({
  node,
  record,
  form,
  creating = false,
  addLine,
  kind = "",
}: {
  node: ViewNode;
  record: RecordData;
  form?: RecordForm;
  creating?: boolean;
  /** Starts Edit with a new line in the table of a field. */
  addLine: (field: string) => void;
  /** What the record is, in the words of its form ("Client"). */
  kind?: string;
}) {
  const children = (
    node.children?.filter((child) => present(child, record, form)) ?? []
  ).map((child) =>
    // where the kind differs from record to record, the record says how it is typed in
    form && child.input && child.input_field
      ? {
          ...child,
          input: {
            ...child.input,
            ...(record[child.input_field] as Partial<InputSchema>),
          },
        }
      : child,
  );
  const value = (child: ViewNode) =>
    child.setting ? (
      <OwnValue node={child} record={record} form={form} />
    ) : form && child.input ? (
      <FieldInput node={child} form={form} record={record} />
    ) : (
      <FieldValue
        node={child}
        record={
          creating && child.start
            ? {
                ...record,
                // a yes or no that is not yet: its empty box, as on the saved record
                [child.field ?? ""]:
                  child.start === "False" ? false : child.start,
              }
            : record
        }
        detail
        add={
          child.input?.type === "lines" && record.actions?.edit?.allowed
            ? () => addLine(child.field!)
            : undefined
        }
      />
    );
  if (
    node.type === "tab" &&
    children.length === 1 &&
    children[0].type === "field"
  )
    return value(children[0]);
  const groups = children.filter((child) => child.type === "group");
  const fields = children.filter((child) => child.type !== "group");
  const blocks = fields.filter((child) => child.block);
  const facts = fields.filter((child) => !child.block);
  const inner = (group: ViewNode) => (
    <GroupFields
      addLine={addLine}
      node={group}
      record={record}
      form={form}
      creating={creating}
    />
  );
  const titled = (group: ViewNode, Heading: "h2" | "h3") => (
    <>
      {group.label && (
        <Heading className={Heading === "h3" ? styles.subHeading : undefined}>
          <LabelUnit label={group.label} reading />
        </Heading>
      )}
      {inner(group)}
    </>
  );
  return (
    <>
      {node.type === "tab" && holdsSettings(node) && (
        <p className={styles.muted}>
          {settingsIntro(node, record.id === "new" ? kind.toLowerCase() : "")}
        </p>
      )}
      {groups.length > 0 &&
        (node.type === "tab" ? (
          <Columns groups={groups}>{(group) => titled(group, "h2")}</Columns>
        ) : (
          groups.map((group) => (
            <Fragment key={group.key}>{titled(group, "h3")}</Fragment>
          ))
        ))}
      {blocks.map((child) => {
        const Widget = view_widgets.get(child.widget ?? "");
        return Widget ? (
          <Widget key={child.key} node={child} record={record} />
        ) : (
          <Fragment key={child.key}>{value(child)}</Fragment>
        );
      })}
      {facts.length > 0 && (
        <FieldGroup>
          {facts.map((child) => (
            <FieldRow
              key={child.key}
              field={false}
              // what is never sent back keeps only its room while read, so Edit moves nothing
              unseen={
                !form &&
                !!child.input &&
                record[child.field ?? ""] === undefined
              }
              label={
                form && child.input ? (
                  <InputLabel node={child} form={form} />
                ) : (
                  <LabelUnit
                    label={child.label}
                    required={child.input?.required}
                    reading
                    help={child.help}
                  />
                )
              }
            >
              {form && child.input
                ? value(child)
                : child.type === "viewwidget"
                  ? (() => {
                      const Widget = view_widgets.get(child.widget ?? "");
                      return Widget ? (
                        <Widget node={child} record={record} />
                      ) : null;
                    })()
                  : value(child)}
            </FieldRow>
          ))}
        </FieldGroup>
      )}
    </>
  );
}
/** A button the role may never use is not drawn; one the state forbids is, with its reason. */
function offered(record: RecordData, node: ViewNode) {
  const state = record.actions?.[node.action ?? ""];
  return Boolean(node.open_action) || Boolean(state && !state.hidden);
}
/** Buttons shown in the record's gear menu: destructive or rarely used verbs. */
function inMenu(node: ViewNode) {
  return node.kind === "menu";
}
export function FormView({
  node,
  record,
  declaredActions,
  run,
  compactTitle = false,
  form,
  creating = false,
  model = "",
}: {
  node: ViewNode;
  record: RecordData;
  declaredActions: ViewAction[];
  /** `saved`: the record a button of New has just saved, which the verb is then run on. */
  run: (verb: string, saved?: RecordData, label?: string) => void;
  compactTitle?: boolean;
  /** Present while the form is being edited: writable fields become inputs in place. */
  form?: RecordForm;
  creating?: boolean;
  /** The record's model, which its chatter is read by. */
  model?: string;
}) {
  const location = usePageLocation();
  const navigate = useNavigate();
  const children = (node.children ?? []).filter((child) =>
    present(child, record, form),
  );
  const chatter = children.find((child) => child.type === "chatter");
  const Chatter = chatter && view_widgets.get("chatter");
  const header = children.find((child) => child.type === "header");
  const addLine = (field: string) => run("edit", undefined, field);
  // As in Odoo, a button of a record that is not saved yet saves it, then does its work.
  async function saveAndRun(verb: string, label: string) {
    const saved = await form?.save();
    if (saved) run(verb, saved, label);
  }
  // While the record is edited or new, Save and Discard stand where its buttons stood.
  const headerActions =
    form || creating
      ? []
      : (header?.children?.filter(
          (child) =>
            child.type === "button" &&
            !inMenu(child) &&
            offered(record, child) &&
            present(child, record),
        ) ?? []);
  const headerStatus =
    header?.children?.filter(
      (child) =>
        !creating && child.type === "statusbar" && present(child, record),
    ) ?? [];
  const groups = children
    .filter((child) => child.type === "group")
    .map((group) => ({
      ...group,
      children: group.children?.filter(
        (field) => field.field !== (node.title ?? "name"),
      ),
    }))
    .filter((group) =>
      group.children?.some((field) => present(field, record, form)),
    );
  const titleHelp = children
    .filter((child) => child.type === "group")
    .flatMap((group) => group.children ?? [])
    .find((item) => item.field === (node.title ?? "name") && item.help);
  // a record may hold its own help (a setting); otherwise the title field's declared one
  const titleHelpText = node.help_field
    ? String(record[node.help_field] ?? "")
    : titleHelp?.help;
  const titleNode = form?.nodes.find(
    (item) => item.field === (node.title ?? "name"),
  );
  // A new person is titled by the first and last name as they are typed (a placeholder until then).
  const typed = ["first_name", "last_name"]
    .map((name) => String(form?.values[name] ?? "").trim())
    .filter(Boolean)
    .join(" ");
  const heading = creating
    ? typed || `New ${node.label.toLowerCase()}`
    : recordName(
        record,
        node.title ?? "name",
        node.title_context,
        compactTitle,
      );
  const tabs = children.filter((child) => child.type === "tab");
  // A lone tab is bare when its content is a labelled block (it names itself); else it keeps its tab.
  const lone =
    tabs.length === 1 && !tabs[0].children?.some((child) => child.block);
  const buttonsHost = useRecordFrameHost("buttons");
  const trackerHost = useRecordFrameHost("tracker");
  const buttons = headerActions.length > 0 && (
    <div className={styles.actions}>
      {headerActions.map((child) => (
        <ActionButton key={child.key} node={child} record={record} run={run} />
      ))}
    </div>
  );
  const trackers = headerStatus.filter((child) => child.type === "statusbar");
  const inHeader = trackerHost
    ? headerStatus.filter((child) => child.type !== "statusbar")
    : headerStatus;
  const asked = new URLSearchParams(location.hash.replace(/^#/, "")).get("tab");
  // The open tab stays open while the page does, also when another one comes before it.
  const [opened, setOpened] = useState({ id: record.id, tab: "" });
  const selected = [
    asked,
    opened.id === record.id ? opened.tab : "",
    tabs[0]?.key,
  ].find((key) => tabs.some((tab) => tab.key === key));
  if (selected && (selected !== opened.tab || record.id !== opened.id))
    setOpened({ id: record.id, tab: selected });
  function openTab(key: string) {
    void navigate({
      to: location.pathname,
      // keep the query: in a workspace it names the chosen child
      search: true,
      hash: `tab=${key}`,
      replace: true,
      state: (previous) => ({ ...previous, navigationKind: "context" }),
    });
  }
  // A refusal at a field of a closed tab opens that tab and puts the cursor in the field.
  const wanted = useRef("");
  useEffect(() => {
    if (!form?.reveal) return; // a form drawn to be looked at has none
    form.reveal.current = (name) => {
      const tab = tabs.find((each) =>
        formInputs(each).some((input) => input.field === name),
      );
      if (!tab) return false;
      wanted.current = `${form.prefix}-${name}`;
      openTab(tab.key);
      return true;
    };
  });
  useEffect(() => {
    const box = wanted.current && document.getElementById(wanted.current);
    if (!box) return;
    wanted.current = "";
    box.focus();
    box.scrollIntoView?.({ block: "center" });
  });
  // By role and declaration, never by state: the row keeps its height between records and on Edit.
  const bare =
    !(form || creating) &&
    !header?.children?.some(
      (child) =>
        child.type === "statusbar" ||
        (child.type === "button" && !inMenu(child) && offered(record, child)),
    );
  return (
    <article
      // the line above it stays in view while the page scrolls
      data-record-sheet
      data-bare-form={bare || undefined}
      data-with-history={Chatter ? true : undefined}
      className={Chatter ? styles.withChatter : undefined}
    >
      {buttonsHost && buttons && createPortal(buttons, buttonsHost)}
      {trackerHost &&
        trackers.map((child) =>
          createPortal(
            <ProgressTracker
              compact
              value={record[child.field ?? ""]}
              stages={child.stages}
              looks={child.looks}
              record={record}
            />,
            trackerHost,
            child.key,
          ),
        )}
      {((!buttonsHost && buttons) || inHeader.length > 0) && (
        <div className={styles.header}>
          {!buttonsHost && buttons}
          {inHeader.length > 0 && (
            <div className={styles.headerStatus}>
              {inHeader.map((child) => (
                <Fragment key={child.key}>
                  {child.type === "statusbar" ? (
                    <ProgressTracker
                      value={record[child.field ?? ""]}
                      stages={child.stages}
                      looks={child.looks}
                      record={record}
                    />
                  ) : (
                    <FieldValue node={child} record={record} />
                  )}
                </Fragment>
              ))}
            </div>
          )}
        </div>
      )}
      {!creating && record.kind === "production" && (
        <p className={styles.notice}>
          Changes to this environment affect live work.
        </p>
      )}
      <div className={styles.sheet}>
        <section className={styles.sheetTop}>
          <div className={styles.recordTitle}>
            <div data-title-stack>
              {node.label && <p data-record-kind>{node.label}</p>}
              <h1 className={titleNode ? styles.sr : styles.title}>
                {heading}
              </h1>
              {form && titleNode && (
                <div className={styles.titleField}>
                  <label
                    htmlFor={inputId(form, titleNode)}
                    className={styles.sr}
                  >
                    {inputLabel(titleNode)}
                  </label>
                  <FieldInput
                    node={titleNode}
                    form={form}
                    record={record}
                    title
                    parent={String(record[node.title_context ?? ""] ?? "")}
                    placeholder={node.title_placeholder || "Name"}
                  />
                </div>
              )}
              {titleHelpText && (
                <span className={styles.titleHelp}>
                  <HelpTip
                    text={titleHelpText}
                    label={titleHelp?.label ?? heading}
                    skipTab={Boolean(form)}
                  />
                </span>
              )}
            </div>
            {/* one rule for every model that Archive retires, as Odoo's ribbon */}
            {!creating && record.active === false && (
              <span className={styles.status} data-tone="danger">
                Archived
              </span>
            )}
            {header?.children
              ?.filter(
                (child) =>
                  child.type !== "button" &&
                  child.type !== "statusbar" &&
                  present(child, record, form) &&
                  // a badge that says what the title says is the word twice (owner rule)
                  (form ||
                    String(record[child.field ?? ""]).toLowerCase() !==
                      heading.toLowerCase()),
              )
              .map((child) => {
                const Widget = view_widgets.get(child.widget ?? "");
                if (Widget)
                  return (
                    <Widget key={child.key} node={child} record={record} />
                  );
                return form && child.input ? (
                  <div key={child.key} className={styles.headerField}>
                    <InputLabel node={child} form={form} />
                    <FieldInput node={child} form={form} record={record} />
                  </div>
                ) : (
                  <FieldValue key={child.key} node={child} record={record} />
                );
              })}
          </div>
          {children.some((child) => child.type === "smartbutton") && (
            <div className={styles.smart} aria-label="Related records">
              {children
                .filter((child) => child.type === "smartbutton")
                .map((child) => (
                  <SmartButton
                    key={child.key}
                    node={child}
                    record={record}
                    action={declaredActions.find(
                      (action) => action.key === child.action,
                    )!}
                    saveAndOpen={() =>
                      void saveAndRun(child.action!, child.label)
                    }
                  />
                ))}
            </div>
          )}
        </section>
        {groups.length > 0 && (
          <Columns groups={groups}>
            {(group) => (
              <>
                {group.label &&
                  group.label !== node.label &&
                  groups.length > 1 &&
                  !namesItself(group, record, form) && (
                    <h2>
                      <LabelUnit
                        label={group.label}
                        reading
                        // a block has no label of its own: its help stands here
                        help={group.children?.find((one) => one.block)?.help}
                      />
                    </h2>
                  )}
                <GroupFields
                  addLine={addLine}
                  node={group}
                  record={record}
                  form={form}
                  creating={creating}
                />
              </>
            )}
          </Columns>
        )}
        {tabs.length === 1 && !lone && (
          <section>
            <GroupFields
              addLine={addLine}
              node={tabs[0]}
              kind={node.label}
              record={record}
              form={form}
              creating={creating}
            />
          </section>
        )}
        {(tabs.length > 1 || lone) && (
          <KeptHeight>
            <Tabs
              selectedKey={selected!}
              onSelectionChange={(key) => openTab(String(key))}
            >
              <TabList
                aria-label={`${node.label} sections`}
                className={styles.tabs}
              >
                {tabs.map((tab) => (
                  <Tab key={tab.key} id={tab.key} className={styles.tab}>
                    {tab.label}
                  </Tab>
                ))}
              </TabList>
              {tabs.map((tab) => (
                <TabPanel key={tab.key} id={tab.key}>
                  <GroupFields
                    addLine={addLine}
                    node={tab}
                    kind={node.label}
                    record={record}
                    form={form}
                    creating={creating}
                  />
                </TabPanel>
              ))}
            </Tabs>
          </KeptHeight>
        )}
      </div>
      {Chatter && (
        <Suspense fallback={null}>
          <Chatter
            key={`${model}/${record.id}`}
            node={chatter!}
            record={record}
            model={model}
          />
        </Suspense>
      )}
    </article>
  );
}
