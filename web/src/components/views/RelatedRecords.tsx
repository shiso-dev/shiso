import { usePageLocation } from "../../lib/use-page-location";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import type { Look, RecordData } from "../../lib/view-types";
import { ListView } from "./ListView";
import { EmptyState } from "./EmptyState";
import { Button } from "../ui/Button";
import { addressOf, breadcrumbTrail, rowHref } from "../../lib/navigation";
import { recordName } from "../../lib/record-name";
import { useOpenCreate } from "../../lib/use-open-create";
import { LATEST_ROWS, relatedQuery, TABLE_ROWS } from "../../lib/view-data";
import { fields, Status, text, Time, type FieldProps } from "./Fields";
import { isNetworkError } from "../../api/connection";
import { ErrorNotice } from "./ErrorNotice";
import { RecordLink } from "./RecordLink";
import styles from "./Views.module.css";

const nothing = () => {};

/** The place of a row in a table: the rank of what is wrong with it; a row with nothing comes last. */
const rankOf = (row: RecordData, field = "") =>
  (row[field] as { rank: number } | null | undefined)?.rank ??
  Number.MAX_SAFE_INTEGER;

/** A related tab of a record (decision 0128): the latest rows of another model's list that belong
 * to it, from that list's own endpoint and filter, so the person sees what the list shows them and
 * no more. A row reads as the model's card says, or `table` draws the list's own columns, and
 * "View all" opens the list filtered. */
function RelatedRecords({ node, record }: FieldProps) {
  const location = usePageLocation();
  const navigate = useNavigate();
  const openCreate = useOpenCreate();
  const { label, card, list, create } = node.related!;
  const parameters = { [node.target_filter!]: text(record.id) };
  const related = useQuery(relatedQuery(node, record.id));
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
  // the server orders by name; the sort keeps that order within one rank
  const rows = [...related.data.results]
    .sort((a, b) => rankOf(a, node.rank) - rankOf(b, node.rank))
    .slice(0, node.table ? TABLE_ROWS : LATEST_ROWS);
  const total = related.data.count;
  const open = (row: RecordData) => {
    const href = rowHref(
      { route: node.route!, routeField: list?.route_field },
      row,
    );
    const breadcrumbs = breadcrumbTrail(location.state.breadcrumbs ?? [], {
      label: recordName(row, card.title),
      href,
    });
    void navigate({
      ...addressOf(href),
      state: { navigationKind: "breadcrumb", pointer: false, breadcrumbs },
    });
  };
  // a table offers it only when more exist than are shown; the short form always leads to the list
  const viewAll = (!list || total > rows.length) && (
    <p className={list ? styles.viewAllTable : undefined}>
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
      {total > rows.length && (
        <span className={styles.muted}>
          {" "}
          {rows.length} of {total}
        </span>
      )}
    </p>
  );
  return (
    <>
      {create && node.help && rows.length === 0 ? (
        <EmptyState>{node.help}</EmptyState>
      ) : list ? (
        <ListView
          node={list}
          rows={rows}
          route={node.route!}
          ordering=""
          sort={nothing}
          open={open}
          prefetch={nothing}
        />
      ) : rows.length === 0 ? (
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
                // the server sends an unset display_field as ""
                label={text(row[node.display_field || card.title])}
              />{" "}
              <span className={styles.muted}>
                <Time value={row[card.time]} detail />
              </span>
            </li>
          ))}
        </ul>
      )}
      {create ? (
        <div className={styles.actions}>
          <Button
            onPress={() =>
              openCreate(
                {
                  route: node.route!,
                  parameters: { [node.target_filter!]: "$id" },
                },
                record,
              )
            }
          >
            Add
          </Button>
          {viewAll}
        </div>
      ) : (
        viewAll
      )}
    </>
  );
}
fields.add("related_records", RelatedRecords);
