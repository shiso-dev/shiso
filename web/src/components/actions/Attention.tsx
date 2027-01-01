import { ClearSearch, clearerOf, EmptyState } from "../views/EmptyState";
import { MINE_HINT } from "../../lib/action-words";
import { exactTime } from "../../lib/local-time";
import { queryOptions, type QueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { PageLocation, usePageLocation } from "../../lib/use-page-location";
import { useServices, pollInterval, type Services } from "../../lib/services";
import { usePrefetch } from "../../lib/prefetch";
import { refetching } from "../../lib/background";
import { useOpenAction } from "../../lib/open-action";
import { records } from "../../lib/navigation";
import { ListView } from "../views/ListView";
import { listQuery, pageAddress, useLoaded } from "../../lib/view-data";
import { ListToolbar } from "../views/ListToolbar";
import { RequestState, useToldFailure } from "../views/RequestState";
import { ErrorNotice } from "../views/ErrorNotice";
import { useRef } from "react";
import type { ListPage, RecordData } from "../../lib/view-types";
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

/** What is wrong, where the status does not say it; else who asked, and when. */
const wrong = (row: RecordData) => {
  const said = row.detail
    ? String(row.detail)
    : row.requested_by
      ? `Requested by ${String(row.requested_by)}, ${exactTime(new Date(String(row.requested_at)))}`
      : "";
  return said ? (
    <small className={`${styles.muted} ${styles.below}`}>{said}</small>
  ) : null;
};

/** The first entry of the filter list. In the address it is `mine=true`, as the header's number
 * links it; the list bar shows it as a filter of its own group, so it narrows the kinds. */
const MINE = {
  type: "filter",
  key: "mine",
  label: "Urgent and mine",
  help: MINE_HINT,
  group: 1,
};

/** The kinds this person has rows of now; the Status filter offers them. */
type Page = ListPage & { filters?: { key: string; label: string }[] };

/** What the search box can search by, and the record a link's `client=` names. */
const SEARCH_BOX = {
  type: "list",
  key: "attention",
  label: "Attention",
  search_options: [
    { key: "client", label: "Client" },
    { key: "label", label: "Item" },
  ],
  address_filters: [
    {
      key: "client",
      label: "Client",
      endpoint: "/api/v1/models/tenancy.client/",
      title: "name",
    },
  ],
};

const FIRST_PAGE = "/api/v1/attention?ordering=urgency";
function attentionQuery({ data }: Pick<Services, "data">, address: string) {
  return queryOptions({
    queryKey: ["attention", address],
    queryFn: (context) => data.read<Page>(address, refetching(context)),
    refetchInterval: () => pollInterval("overview"),
  });
}
const narrowedMore = (params: URLSearchParams) =>
  ["search", "filter", "client"].some((key) => params.get(key));
/** The first page for the search, filters and page size in the address. */
const addressFor = (params: URLSearchParams) =>
  FIRST_PAGE +
  ["search", "search_field", "filter", "client", "mine", "page_size", "cursor"]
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
  const address = addressFor(params);
  const start = Math.max(0, Number(params.get("start") ?? 0) || 0);
  // Attention itself as the step a record is reached from, also when opened by its address.
  const crumbs = [{ label: "Attention", href: location.href }];
  const here = {
    ...location,
    state: { ...location.state, breadcrumbs: crumbs },
  };
  const page = useLoaded(attentionQuery(services, address))!;
  const told = useToldFailure(page);
  // A new search or page keeps the rows on view until its own arrive.
  const last = useRef(page.data);
  if (page.data) last.current = page.data;
  // Not after a failure: asked again, it keeps its message, not the rows of another search.
  const data =
    page.data ??
    (page.isPending && page.errorUpdateCount === 0 ? last.current : undefined);
  const mine = params.get("mine") === "true";
  const filter = params.get("filter") ?? "";
  // The list bar's view of the address, and its changes back into the address.
  const barParams = new URLSearchParams(params);
  if (mine) {
    barParams.delete("mine");
    barParams.set("filter", filter ? `mine,${filter}` : "mine");
  }
  function change(
    values: Record<string, string | undefined>,
    replace?: boolean,
  ) {
    if ("filter" in values) {
      const keys = (values.filter ?? "").split(",").filter(Boolean);
      values = {
        ...values,
        mine: keys.includes("mine") ? "true" : undefined,
        filter: keys.filter((key) => key !== "mine").join(",") || undefined,
      };
    }
    const next = new URLSearchParams(params);
    next.delete("cursor");
    next.delete("start");
    for (const [key, value] of Object.entries(values)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    void navigate({
      to: location.pathname,
      replace,
      search: () => Object.fromEntries(next),
      state: {
        ...location.state,
        navigationKind: "menu",
        pointer: false,
      },
    });
  }
  return (
    <section>
      <p id="attention-order" className={styles.sr}>
        Incidents and failures first, then what can wait, such as approvals and
        out-of-date data, then the rest. Within each group, production comes
        first, then what is critical, then the oldest.
      </p>
      <ListToolbar
        label="Attention"
        filters={[
          MINE,
          ...(data?.filters ?? []).map((one) => ({ type: "filter", ...one })),
        ]}
        node={SEARCH_BOX}
        params={barParams}
        page={data}
        start={start}
        change={change}
        step={(link, at) => {
          const next = pageAddress(link, location.pathname, at);
          delete next.search.ordering; // the page's own, as in `FIRST_PAGE`
          void navigate({
            to: next.route,
            search: () => next.search,
            state: {
              ...location.state,
              navigationKind: "menu",
              pointer: false,
            },
          });
        }}
      />
      {data && told && (
        <ErrorNotice error={told.error} retry={() => told.refetch()}>
          Could not refresh. Your last data is still shown.
        </ErrorNotice>
      )}
      <div className={data ? styles.card : undefined}>
        {data && mine && data.count === 0 && !narrowedMore(params) ? (
          <EmptyState>
            Nothing urgent, and nothing waits for your approval.
            <button
              type="button"
              className={styles.textButton}
              onClick={() => {
                change({ mine: undefined });
                // the button goes with the empty result
                document.getElementById("list-search")?.focus();
              }}
            >
              Show everything
            </button>
          </EmptyState>
        ) : data ? (
          <ClearSearch value={clearerOf(params, change)}>
            <PageLocation value={here}>
              <ListView
                routeField="route"
                describedBy="attention-order"
                recordField="label"
                below={wrong}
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
                    {
                      type: "field",
                      key: "client",
                      field: "client_name",
                      label: "Client",
                      phone_priority: 2,
                      widget: "reference",
                      route: "/clients",
                      reference_id: "client",
                      weight: 2,
                    },
                    {
                      type: "field",
                      key: "raised",
                      field: "raised_at",
                      widget: "time",
                      label: "Raised",
                      phone_priority: 3,
                    },
                  ],
                }}
                rows={data.results.map((row) => ({
                  ...row,
                  id: `${row.kind}:${row.id}`,
                }))}
                filtered={["search", "filter", "client", "mine"].some((key) =>
                  params.has(key),
                )}
                route=""
                ordering=""
                sort={() => {}}
                open={(row) => {
                  const href = String(row.route);
                  // A line of several opens their list: no record, so nothing to page through.
                  if (row.list_label) {
                    open(href, {
                      navigationKind: "drill-in",
                      breadcrumbs: [
                        ...crumbs,
                        { label: String(row.list_label), href },
                      ],
                    });
                    return;
                  }
                  // The pager walks this page's records, kept under the list's own cache key.
                  const url = new URL(address, window.location.origin);
                  queryClient.setQueryData(
                    listQuery("/api/v1/attention", url.search).queryKey,
                    data,
                  );
                  const recordTrail = {
                    model: "",
                    endpoint: "/api/v1/attention",
                    route: location.pathname,
                    label: "Attention",
                    listHref: location.href,
                    pageHref: location.pathname + url.search,
                    start,
                    // Two items may open one page, so the row is found by kind and id.
                    index: records(data).results.findIndex(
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
            </PageLocation>
          </ClearSearch>
        ) : (
          <RequestState error={page.error} retry={() => page.refetch()} />
        )}
      </div>
    </section>
  );
}
