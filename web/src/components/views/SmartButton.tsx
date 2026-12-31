import { usePageLocation } from "../../lib/use-page-location";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import type { RecordData, ViewAction, ViewNode } from "../../lib/view-types";
import { listQuery, smartButtonSearch } from "../../lib/view-data";
import { Icon } from "./Icon";
import styles from "./Views.module.css";
import { breadcrumbTrail } from "../../lib/navigation";

export function SmartButton({
  node,
  record,
  action,
  saveAndOpen,
}: {
  node: ViewNode;
  record: RecordData;
  action: ViewAction;
  /** A record that is not saved yet is saved first, as in Odoo. */
  saveAndOpen?: () => void;
}) {
  const location = usePageLocation();
  const unsaved = record.id === "new";
  const { parameters, search } = smartButtonSearch(action, record);
  const target = action.route + search;
  const query = useQuery({
    ...listQuery(action.endpoint, search),
    refetchInterval: false,
    enabled: !unsaved,
  });
  if (unsaved)
    return (
      <button
        type="button"
        className={styles.button}
        data-kind="secondary"
        // a figure of nothing yet: the Tab key goes from the name to the next field
        tabIndex={-1}
        onClick={saveAndOpen}
      >
        <b>0</b> <span>{node.label}</span>
      </button>
    );
  return (
    <Link
      className={styles.button}
      data-kind="secondary"
      to={action.route}
      search={() => parameters}
      state={{
        pointer: false,
        navigationKind: "breadcrumb",
        breadcrumbs: breadcrumbTrail(location.state.breadcrumbs ?? [], {
          label: node.label,
          href: target,
        }),
      }}
    >
      <b>
        {query.data?.count ??
          (query.isError ? "Unavailable" : <Icon name="loader-circle" />)}
      </b>{" "}
      <span>
        {query.data?.count === 1
          ? node.label.replace(/ies$/, "y").replace(/s$/, "")
          : node.label}
      </span>
    </Link>
  );
}
