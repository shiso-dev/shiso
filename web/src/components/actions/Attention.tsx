import {
  queryOptions,
  useQuery,
  type QueryClient,
} from "@tanstack/react-query";
import { useServices, pollInterval, type Services } from "../../lib/services";
import { usePrefetch } from "../../lib/prefetch";
import { refetching } from "../../lib/background";
import { useOpenAction } from "../../lib/open-action";
import { ListView } from "../views/ListView";
import { ListPager } from "../views/ListPager";
import { RequestState } from "../views/RequestState";
import { useState } from "react";
import type { ListPage } from "../../lib/view-types";
import styles from "../views/Views.module.css";
import { fields, FieldValue, Status, type FieldProps } from "../views/Fields";

const labels: Record<string, string> = {
  waiting_for_approval: "Waiting for approval",
  failed_operation: "Failed",
  operation_needs_attention: "Needs attention",
  rejected_operation: "Rejected",
  offline_host: "Offline",
  stale_environment: "Out of date",
  unknown_environment: "Not checked yet",
  open_proposal: "Suggested change",
  unassigned_database: "Not adopted",
  needs_separation: "Needs separation",
  same_project_not_approved: "Same project and host, not approved",
  open_incident: "Open incident",
};
function AttentionState({ record }: FieldProps) {
  const kind = String(record.kind);
  const freshness = (
    {
      offline_host: "offline",
      stale_environment: "stale",
      unknown_environment: "unknown",
    } as Record<string, string>
  )[kind];
  return freshness ? (
    <FieldValue
      node={{
        type: "field",
        key: "observed",
        field: "observation",
        widget: "observed",
        label: "State",
      }}
      record={{ ...record, observation: { freshness } }}
    />
  ) : (
    <Status value={labels[kind] ?? "Needs attention"} />
  );
}
fields.add("attention_state", AttentionState);

const FIRST_PAGE = "/api/v1/attention?ordering=urgency";
function attentionQuery({ data }: Pick<Services, "data">, address: string) {
  return queryOptions({
    queryKey: ["attention", address],
    queryFn: (context) => data.read<ListPage>(address, refetching(context)),
    refetchInterval: () => pollInterval("overview"),
  });
}
/** The first page of the table, read by the route loader before this page replaces the screen. */
export const queries = (
  services: Pick<Services, "data">,
  queryClient: QueryClient,
) => [queryClient.prefetchQuery(attentionQuery(services, FIRST_PAGE))];

export default function Attention() {
  const services = useServices();
  const prefetch = usePrefetch();
  const open = useOpenAction();
  const [address, setAddress] = useState(FIRST_PAGE);
  const [start, setStart] = useState(0);
  const page = useQuery(attentionQuery(services, address));
  const pager = page.data && (
    <div className={styles.toolbar}>
      <ListPager
        page={page.data}
        start={start}
        size={services.startData.page_size}
        label="Attention pages"
        step={(link, at) => {
          const url = new URL(link, window.location.origin);
          setAddress(url.pathname + url.search);
          setStart(at);
        }}
      />
    </div>
  );
  return (
    <section>
      <p id="attention-order" className={styles.sr}>
        Production first, then failed and offline items, requests waiting for
        approval, out-of-date data and found items. Oldest first within each
        group.
      </p>
      <div className={styles.card}>
        {pager}
        {page.data ? (
          <ListView
            routeField="route"
            describedBy="attention-order"
            recordField="label"
            node={{
              type: "list",
              key: "attention",
              label: "Attention",
              children: [
                {
                  type: "field",
                  key: "state",
                  field: "kind",
                  label: "Status",
                  widget: "attention_state",
                  weight: 1,
                  phone_priority: 2,
                },
                {
                  type: "field",
                  key: "label",
                  field: "label",
                  label: "Item",
                  weight: 3,
                },
                {
                  type: "field",
                  key: "raised",
                  field: "raised_at",
                  widget: "time",
                  label: "Raised",
                },
              ],
            }}
            rows={page.data.results.map((row) => ({
              ...row,
              id: `${row.kind}:${row.id}`,
            }))}
            route=""
            ordering=""
            sort={() => {}}
            open={(row) => open(String(row.route))}
            prefetch={(row) => prefetch.path(String(row.route))}
          />
        ) : (
          <RequestState error={page.error} retry={() => void page.refetch()} />
        )}
      </div>
    </section>
  );
}
