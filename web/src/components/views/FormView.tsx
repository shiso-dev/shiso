import { usePageLocation } from "../../lib/use-page-location";
import { Fragment, Suspense, useState } from "react";
import { createPortal } from "react-dom";
import { Tab, TabList, TabPanel, Tabs } from "react-aria-components";
import { KeptHeight } from "./KeptHeight";
import { useNavigate } from "@tanstack/react-router";
import { evaluateDomain } from "../../lib/domains";
import type { RecordForm } from "../../lib/use-record-form";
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

/** In edit mode every writable field is present, empty or not, at its declared place. */
function present(
  node: ViewNode,
  record: RecordData,
  form?: RecordForm,
  creating = false,
): boolean {
  // While editing, a condition reads what the form holds now, not only what was saved.
  const now = form ? { ...record, ...form.values } : record;
  if (form && node.input)
    return !node.visible || evaluateDomain(node.visible, now);
  // New shows the record's form empty: read-only fields keep their place and their label
  if (creating && node.field) {
    // a section that lists what a saved record has is not on New
    if (node.block && record[node.field] == null) return false;
    return !node.visible || evaluateDomain(node.visible, now);
  }
  // a related list's display field is one of its rows', not of this record
  if (
    !node.target_filter &&
    node.display_field &&
    record[node.display_field] == null
  )
    return false;
  if (node.visible && !evaluateDomain(node.visible, now)) return false;
  if (node.field)
    return record[node.field] !== undefined && record[node.field] !== null;
  return (
    !node.children ||
    node.children.some((child) => present(child, record, form, creating))
  );
}
// The tables that show their own label as a caption.
const CAPTIONED = new Set(["line_table", "capabilities", "detail_rows"]);
/** A group that holds one such table is titled by the table itself: the heading is said once. */
function namesItself(
  group: ViewNode,
  record: RecordData,
  form?: RecordForm,
  creating = false,
) {
  const shown = group.children?.filter((child) =>
    present(child, record, form, creating),
  );
  return (
    shown?.length === 1 &&
    CAPTIONED.has(shown[0].widget ?? "") &&
    (Boolean(form) || record[shown[0].field ?? ""] != null)
  );
}
function GroupFields({
  node,
  record,
  form,
  creating = false,
}: {
  node: ViewNode;
  record: RecordData;
  form?: RecordForm;
  creating?: boolean;
}) {
  const children = (
    node.children?.filter((child) => present(child, record, form, creating)) ??
    []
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
    form && child.input ? (
      <FieldInput node={child} form={form} record={record} />
    ) : (
      <FieldValue
        node={child}
        record={
          creating && child.start
            ? { ...record, [child.field ?? ""]: child.start }
            : record
        }
        detail
      />
    );
  if (
    node.type === "tab" &&
    children.length === 1 &&
    children[0].type === "field"
  )
    return value(children[0]);
  const blocks = children.filter((child) => child.block);
  const facts = children.filter((child) => !child.block);
  return (
    <>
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
  run: (verb: string) => void;
  compactTitle?: boolean;
  /** Present while the form is being edited: writable fields become inputs in place. */
  form?: RecordForm;
  creating?: boolean;
  /** The record's model, which its chatter is read by. */
  model?: string;
}) {
  const location = usePageLocation();
  const navigate = useNavigate();
  const children = (node.children ?? []).filter(
    (child) =>
      present(child, record, form, creating) &&
      !(creating && child.type === "smartbutton") &&
      // a tab that only lists what hangs on the record (its `id`) has nothing before the save
      !(
        creating &&
        child.type === "tab" &&
        child.children?.every((field) => field.field === "id")
      ),
  );
  const chatter = children.find((child) => child.type === "chatter");
  // A record that is not saved yet has no history.
  const Chatter = chatter && !creating && view_widgets.get("chatter");
  const header = children.find((child) => child.type === "header");
  const headerActions =
    header?.children?.filter(
      (child) =>
        !creating &&
        child.type === "button" &&
        !inMenu(child) &&
        offered(record, child) &&
        present(child, record),
    ) ?? [];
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
      group.children?.some((field) => present(field, record, form, creating)),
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
  // The small line above the title names the kind of record, unless the title already says it.
  const words = (value: string): string[] =>
    value.toLowerCase().match(/[a-z0-9]+/g) ?? [];
  // New keeps the line the record has, so nothing moves after Save.
  const showKind =
    Boolean(node.label) &&
    (creating ||
      !words(node.label).some((word) => words(heading).includes(word)));
  const tabs = children.filter((child) => child.type === "tab");
  // A lone tab is bare when its content is a labelled block (it names itself); else it keeps its tab.
  const lone =
    tabs.length === 1 && !tabs[0].children?.some((child) => child.block);
  const buttonsHost = useRecordFrameHost("buttons");
  const trackerHost = useRecordFrameHost("tracker");
  const buttons = headerActions.length > 0 && (
    <div className={styles.actions}>
      {headerActions.map((child) => (
        <ActionButton
          key={child.key}
          node={child}
          record={record}
          run={run}
          // Edit gives way to Save and Discard but keeps its place, so nothing slides
          held={Boolean(form) && child.action === "edit"}
        />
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
  // By role and declaration, never by state: the row keeps its height between records and on Edit.
  const bare = !header?.children?.some(
    (child) =>
      child.type === "statusbar" ||
      (child.type === "button" &&
        !inMenu(child) &&
        (creating || offered(record, child))),
  );
  return (
    <article
      // the line above it stays in view while the page scrolls
      data-record-sheet
      data-bare-form={bare || undefined}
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
              {showKind && <p data-record-kind>{node.label}</p>}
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
                  />
                ))}
            </div>
          )}
        </section>
        {groups.length > 0 && (
          <section className={styles.groups} data-grid="form">
            {[0, 1].map(
              (side) =>
                groups.some((_, index) => index % 2 === side) && (
                  <div key={side} className={styles.column}>
                    {groups.map(
                      (group, index) =>
                        index % 2 === side && (
                          <div key={group.key} style={{ order: index }}>
                            {group.label &&
                              group.label !== node.label &&
                              groups.length > 1 &&
                              !namesItself(group, record, form, creating) && (
                                <h2>
                                  <LabelUnit
                                    label={group.label}
                                    reading
                                    // a block has no label of its own: its help stands here
                                    help={
                                      group.children?.find((one) => one.block)
                                        ?.help
                                    }
                                  />
                                </h2>
                              )}
                            <GroupFields
                              node={group}
                              record={record}
                              form={form}
                              creating={creating}
                            />
                          </div>
                        ),
                    )}
                  </div>
                ),
            )}
          </section>
        )}
        {tabs.length === 1 && !lone && (
          <section>
            <GroupFields
              node={tabs[0]}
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
              onSelectionChange={(key) => {
                void navigate({
                  to: location.pathname,
                  // keep the query: in a workspace it names the chosen child
                  search: true,
                  hash: `tab=${key}`,
                  replace: true,
                  state: (previous) => ({
                    ...previous,
                    navigationKind: "context",
                  }),
                });
              }}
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
                    node={tab}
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
