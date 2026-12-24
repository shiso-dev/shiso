import { usePageLocation } from "../../lib/use-page-location";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { readJSON } from "../../api/client";
import type { ListPage, Look } from "../../lib/view-types";
import { fields, Status, text, Time, type FieldProps } from "./Fields";
import { isNetworkError } from "../../api/connection";
import { ErrorNotice } from "./ErrorNotice";
import { RecordLink } from "./RecordLink";
import styles from "./Views.module.css";
import { breadcrumbTrail } from "../../lib/navigation";

const LATEST = 5;

/** A related tab of a record (decision 0128): the latest rows of another model's list that belong
 * to it, from that list's own endpoint and filter, so the person sees what the list shows them and
 * no more. A row reads as the model's card says, and "View all" opens the list filtered. */
function RelatedRecords({ node, record }: FieldProps) {
  const location = usePageLocation();
  const { endpoint, label, card } = node.related!;
  const parameters = { [node.target_filter!]: text(record.id) };
  const query = new URLSearchParams({
    ...parameters,
    ...(node.ordering ? { ordering: node.ordering } : {}),
    page_size: String(LATEST),
  }).toString();
  const related = useQuery({
    queryKey: ["related-records", endpoint, query],
    queryFn: () => readJSON<ListPage>(`${endpoint}?${query}`),
    retry: false,
  });
  if (related.isPending) return null;
  const name = label.toLowerCase();
  // The last data stays on show through a failed refresh; with none, a lost connection waits
  // quietly for the shell's banner and any other failure offers a retry.
  if (!related.data)
    return isNetworkError(related.error) ? (
      <p role="status">Waiting for the connection…</p>
    ) : (
      <ErrorNotice error={related.error!} retry={() => void related.refetch()}>
        Could not load the {name}.
      </ErrorNotice>
    );
  const rows = related.data.results;
  return (
    <>
      {rows.length === 0 ? (
        <p className={styles.muted}>No {name} yet.</p>
      ) : (
        <ul className={styles.stepList}>
          {rows.map((row) => (
            <li key={String(row.id)}>
              <Status
                value={row[card.statuses]}
                // a computed status sends its look with the row; a choice has it on the card
                look={
                  (row[`${card.statuses}_look`] as Look | undefined) ??
                  card.looks[text(row[card.statuses])]
                }
              />{" "}
              <RecordLink
                to={`${node.route}/${text(row.id)}`}
                label={text(row[card.title])}
              />{" "}
              <span className={styles.muted}>
                <Time value={row[card.time]} detail />
              </span>
            </li>
          ))}
        </ul>
      )}
      <Link
        to={node.route!}
        search={() => parameters}
        state={{
          pointer: false,
          navigationKind: "breadcrumb",
          breadcrumbs: breadcrumbTrail(location.state.breadcrumbs ?? [], {
            label,
            href: `${node.route}?${new URLSearchParams(parameters)}`,
          }),
        }}
      >
        View all
      </Link>
    </>
  );
}
fields.add("related_records", RelatedRecords);
