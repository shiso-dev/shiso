import { Link } from "@tanstack/react-router";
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

/** What a person must know before going on: the coloured note, in place of a label and value. */
view_widgets.add("notice", ({ node, record }) => (
  <p className={styles.notice}>
    <Icon name="triangle-alert" />
    <span className={styles.sr}>Warning: </span> {String(record[node.field!])}
  </p>
));
