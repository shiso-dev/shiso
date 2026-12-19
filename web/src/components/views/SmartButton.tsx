import { usePageLocation } from "../../lib/use-page-location";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import type { RecordData, ViewAction, ViewNode } from "../../lib/view-types";
import { listQuery } from "../../lib/view-data";
import { text } from "./Fields";
import { Icon } from "./Icon";
import styles from "./Views.module.css";

export function SmartButton({
  node,
  record,
  action,
}: {
  node: ViewNode;
  record: RecordData;
  action: ViewAction;
}) {
  const location = usePageLocation();
  const parameters = Object.fromEntries(
    Object.entries(action.parameters).map(([key, value]) => [
      key,
      value.startsWith("$") ? text(record[value.slice(1)]) : value,
    ]),
  );
  const search = "?" + new URLSearchParams(parameters);
  const target = action.route + search;
  const query = useQuery(listQuery(action.endpoint, search));
  return (
    <Link
      className={styles.button}
      data-kind="secondary"
      to={action.route}
      search={() => parameters}
      state={{
        pointer: false,
        navigationKind: "breadcrumb",
        breadcrumbs: [
          ...(location.state.breadcrumbs ?? []),
          { label: node.label, href: target },
        ],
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
