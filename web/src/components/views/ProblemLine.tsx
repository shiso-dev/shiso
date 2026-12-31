import { Link } from "@tanstack/react-router";
import { usePageLocation } from "../../lib/use-page-location";
import type { RecordData, ViewNode } from "../../lib/view-types";
import { Status, view_widgets } from "./Fields";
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
  if (!line) return null;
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

/** By whom and when the Odoo was stopped: a state of its own, not a problem. */
view_widgets.add("stopped_line", ({ node, record }) => {
  const stop = record[node.field!] as {
    at: string;
    by: string | null;
    href: string | null;
  } | null;
  if (!stop) return null;
  const when = new Date(stop.at).toLocaleString("en-GB", {
    dateStyle: "medium",
    timeStyle: "short",
  });
  return (
    <p className={styles.problemLine}>
      <Status
        value=""
        look={{
          label: "Stopped on purpose",
          tone: "neutral",
          icon: "circle-stop",
        }}
      />
      {stop.by ? ` by ${stop.by}` : ""}
      {", "}
      {stop.href ? <RecordLink to={stop.href} label={when} /> : when}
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
