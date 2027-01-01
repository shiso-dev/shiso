import { Link } from "@tanstack/react-router";
import { Fragment, lazy, Suspense } from "react";
import { later } from "../../lib/error-routing";
import { clock } from "./service-words";
import { usePageLocation } from "../../lib/use-page-location";
import type { RecordData, ViewNode } from "../../lib/view-types";
import { view_widgets } from "./Fields";
import { Icon } from "./Icon";
import { RecordLink } from "./RecordLink";
import styles from "./Views.module.css";

/** The one thing that is wrong with a record, as a warning in the server's tone, with the way to
 * the rest. */
function ProblemLine({ node, record }: { node: ViewNode; record: RecordData }) {
  const location = usePageLocation();
  const line = record[node.field!] as {
    tone: string;
    icon: string;
    text: string;
    href: string | null;
    more: number;
    tab: string;
    /** The way to where it is put right, where that is another record. */
    link?: { label: string; href: string } | null;
  } | null;
  // said once: where the state line under it has the same words, that line says them
  const state = record.odoo_state as
    { text: string; says?: string } | null | undefined;
  if (!line || state?.text === line.text || state?.says === line.text)
    return null;
  return (
    <p className={styles.problemLine} data-tone={line.tone}>
      <Icon name={line.icon} />
      <span className={styles.sr}>Warning: </span>
      {line.href ? (
        <RecordLink to={line.href} label={line.text} />
      ) : (
        <span>{line.text}</span>
      )}
      {line.link && (
        <>
          {" "}
          <RecordLink to={line.link.href} label={line.link.label} />
        </>
      )}
      {line.more > 0 && (
        <>
          {" · "}
          <Link
            to={location.pathname}
            search={true}
            hash={`tab=${line.tab}`}
            replace
          >
            and {line.more} more
          </Link>
        </>
      )}
    </p>
  );
}
view_widgets.add("problem_line", ProblemLine);

const ServiceLine = lazy(later(() => import("./ServiceLine")));
const waiting = <p className={styles.serviceLine} />;

/** Whether the Odoo of an environment runs: the one line under its name. */
view_widgets.add("odoo_state", ({ record }) =>
  record.odoo_state ? (
    <Suspense fallback={waiting}>
      <ServiceLine model="tenancy.Environment" record={record} />
    </Suspense>
  ) : null,
);

/** What a failed restart, start or stop left behind, and what to do next. */
view_widgets.add("failure_note", ({ node, record }) => {
  const note = record[node.field!] as {
    text: string;
    at: string | null;
    links: { label: string; href: string }[];
  } | null;
  if (!note) return null;
  const sentence = note.text.replace("{time}", note.at ? clock(note.at) : "");
  // each link on its name in the sentence; one whose name it lacks follows it
  const unplaced = [...note.links];
  const names = unplaced.map((link) =>
    link.label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"),
  );
  const parts = names.length
    ? sentence.split(new RegExp(`(${names.join("|")})`))
    : [sentence];
  const anchor = (link: { label: string; href: string }) => (
    <RecordLink key={link.href} to={link.href} label={link.label} />
  );
  const placed = parts.map((part) => {
    const at = unplaced.findIndex((link) => link.label === part);
    return at < 0 ? part : anchor(unplaced.splice(at, 1)[0]);
  });
  return (
    <p className={styles.problemLine} data-tone="danger">
      <Icon name="circle-x" />
      <span>
        {placed}
        {unplaced.map((link) => (
          <Fragment key={link.href}> {anchor(link)}</Fragment>
        ))}
      </span>
    </p>
  );
});

/** What a person must know before going on: the coloured note, in place of a label and value. */
view_widgets.add("notice", ({ node, record }) => (
  <p className={styles.notice}>
    <Icon name="triangle-alert" />
    <span className={styles.sr}>Warning: </span> {String(record[node.field!])}
  </p>
));
