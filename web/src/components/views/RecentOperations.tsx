import { usePageLocation } from "../../lib/use-page-location";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { readJSON } from "../../api/client";
import type { ListPage } from "../../lib/view-types";
import type { Look } from "../../lib/view-types";
import { fields, Status, text, Time, type FieldProps } from "./Fields";
import { isNetworkError } from "../../api/connection";
import { ErrorNotice } from "./ErrorNotice";
import { RecordLink } from "./RecordLink";
import styles from "./Views.module.css";
import { modelRoute } from "../../api/model-path";
import { breadcrumbTrail } from "../../lib/navigation";

const LATEST = 5;

/** The tab of an environment or a server (decision 0128): the latest operations that apply to
 * it, from the Operations list's own endpoint and filter, so the person sees what that list shows
 * them and no more. The newest are first, and "View all" opens the global list filtered. */
function RecentOperations({ node, record }: FieldProps) {
  const location = usePageLocation();
  const filter = node.target_filter ?? "";
  const parameters = { [filter]: text(record.id) };
  const operations = useQuery({
    queryKey: ["recent-operations", filter, record.id],
    queryFn: () =>
      readJSON<ListPage>(
        `${modelRoute("operations.operation")}?${new URLSearchParams({ ...parameters, page_size: String(LATEST) })}`,
      ),
    retry: false,
  });
  if (operations.isPending) return null;
  // The last data stays on show through a failed refresh; with none, a lost connection waits
  // quietly for the shell's banner and any other failure offers a retry.
  if (!operations.data)
    return isNetworkError(operations.error) ? (
      <p role="status">Waiting for the connection…</p>
    ) : (
      <ErrorNotice
        error={operations.error!}
        retry={() => void operations.refetch()}
      >
        Could not load the operations.
      </ErrorNotice>
    );
  const rows = operations.data.results;
  return (
    <>
      {rows.length === 0 ? (
        <p className={styles.muted}>No operations yet.</p>
      ) : (
        <ul className={styles.stepList}>
          {rows.map((row) => (
            <li key={String(row.id)}>
              <Status value={row.status} look={row.status_look as Look} />{" "}
              <RecordLink
                to={`/operations/${text(row.id)}`}
                label={text(row.summary)}
              />{" "}
              <span className={styles.muted}>
                <Time value={row.created_at} detail />
              </span>
            </li>
          ))}
        </ul>
      )}
      <Link
        to={node.route ?? "/operations"}
        search={() => parameters}
        state={{
          pointer: false,
          navigationKind: "breadcrumb",
          breadcrumbs: breadcrumbTrail(location.state.breadcrumbs ?? [], {
            label: "Operations",
            href: `${node.route}?${new URLSearchParams(parameters)}`,
          }),
        }}
      >
        View all
      </Link>
    </>
  );
}
fields.add("recent_operations", RecentOperations);
