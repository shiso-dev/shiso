import { queryOptions, type QueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { usePageLocation } from "../../lib/use-page-location";
import { useServices, pollInterval, type Services } from "../../lib/services";
import { usePrefetch } from "../../lib/prefetch";
import { refetching } from "../../lib/background";
import { useOpenAction } from "../../lib/open-action";
import { ListView } from "../views/ListView";
import { listQuery, useLoaded } from "../../lib/view-data";
import { ListToolbar } from "../views/ListToolbar";
import { RequestState } from "../views/RequestState";
import { ErrorNotice } from "../views/ErrorNotice";
import { useRef, useState } from "react";
import type { ListPage } from "../../lib/view-types";
import styles from "../views/Views.module.css";
import { fields, Status, type FieldProps } from "../views/Fields";

function AttentionState({ record }: FieldProps) {
  return (
    <Status
      value={record.status}
      look={{
        label: String(record.status),
        tone: String(record.tone),
        icon: String(record.icon),
      }}
    />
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
/** The first page for the search and page size in the address. */
const addressFor = (params: URLSearchParams) =>
  FIRST_PAGE +
  ["search", "page_size"]
    .filter((key) => params.get(key))
    .map((key) => `&${key}=${encodeURIComponent(params.get(key)!)}`)
    .join("");
/** That page, read by the route loader before this page replaces the screen. */
export const queries = (
  services: Pick<Services, "data">,
  queryClient: QueryClient,
  search: string,
) => [
  queryClient.prefetchQuery(
    attentionQuery(services, addressFor(new URLSearchParams(search))),
  ),
];

export default function Attention() {
  const services = useServices();
  const prefetch = usePrefetch();
  const open = useOpenAction();
  const { queryClient } = services;
  const location = usePageLocation();
  const navigate = useNavigate();
  // The same bar as every list: the search and the page size live in the address.
  const params = new URLSearchParams(location.searchStr);
  const [stepped, setStepped] = useState({ key: "", address: "", start: 0 });
  const here = stepped.key === params.toString();
  const address = (here && stepped.address) || addressFor(params);
  const start = here ? stepped.start : 0;
  const page = useLoaded(attentionQuery(services, address))!;
  // A new search or page keeps the rows on view until its own arrive.
  const last = useRef(page.data);
  if (page.data) last.current = page.data;
  // Not after a failure: asked again, it keeps its message, not the rows of another search.
  const data =
    page.data ??
    (page.isPending && page.errorUpdateCount === 0 ? last.current : undefined);
  return (
    <section>
      <p id="attention-order" className={styles.sr}>
        Incidents and failures first, then what can wait, such as approvals and
        out-of-date data, then the rest. Within each group, production comes
        first, then the oldest.
      </p>
      <ListToolbar
        label="Attention"
        filters={[]}
        params={params}
        page={data}
        start={start}
        change={(values) => {
          const next = new URLSearchParams(params);
          for (const [key, value] of Object.entries(values)) {
            if (value) next.set(key, value);
            else next.delete(key);
          }
          void navigate({
            to: location.pathname,
            search: () => Object.fromEntries(next),
            state: {
              ...location.state,
              navigationKind: "menu",
              pointer: false,
            },
          });
        }}
        step={(link, at) => {
          const url = new URL(link, window.location.origin);
          setStepped({
            key: params.toString(),
            address: url.pathname + url.search,
            start: at,
          });
        }}
      />
      {data && page.error && (
        <ErrorNotice error={page.error} retry={() => page.refetch()}>
          Could not refresh. Your last data is still shown.
        </ErrorNotice>
      )}
      <div className={data ? styles.card : undefined}>
        {data ? (
          <ListView
            routeField="route"
            describedBy="attention-order"
            recordField="label"
            node={{
              type: "list",
              key: "attention",
              label: "Attention",
              items: "items needing attention",
              empty: "Nothing needs attention.",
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
                // only a page with incidents has something to say here
                ...(data.results.some((row) => row.detail)
                  ? [
                      {
                        type: "field" as const,
                        key: "detail",
                        field: "detail",
                        label: "Kind",
                        weight: 2,
                        phone_priority: 2,
                      },
                    ]
                  : []),
                {
                  type: "field",
                  key: "raised",
                  field: "raised_at",
                  widget: "time",
                  label: "Raised",
                },
              ],
            }}
            rows={data.results.map((row) => ({
              ...row,
              id: `${row.kind}:${row.id}`,
            }))}
            filtered={params.has("search")}
            route=""
            ordering=""
            sort={() => {}}
            open={(row) => {
              const href = String(row.route);
              // The pager walks this page of items, kept under the list's own cache key.
              const url = new URL(address, window.location.origin);
              queryClient.setQueryData(
                listQuery("/api/v1/attention", url.search).queryKey,
                data,
              );
              const crumbs = [{ label: "Attention", href: location.href }];
              const recordTrail = {
                model: "",
                endpoint: "/api/v1/attention",
                route: location.pathname,
                label: "Attention",
                listHref: location.href,
                pageHref: location.pathname + url.search,
                start,
                // Two items may open one page, so the row is found by kind and id.
                index: data.results.findIndex(
                  (item) => `${item.kind}:${item.id}` === row.id,
                ),
                crumbs,
                routeField: "route",
                titleField: "label",
              };
              open(href, {
                navigationKind: "drill-in",
                recordTrail,
                breadcrumbs: [
                  ...crumbs,
                  { label: String(row.label), href, recordTrail },
                ],
              });
            }}
            prefetch={(row) => prefetch.path(String(row.route))}
          />
        ) : (
          <RequestState error={page.error} retry={() => page.refetch()} />
        )}
      </div>
    </section>
  );
}
