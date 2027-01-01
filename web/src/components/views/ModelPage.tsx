import { isFiltered } from "../../lib/filtered";
import { ClearSearch, clearerOf } from "./EmptyState";
import { usePageLocation } from "../../lib/use-page-location";
import { Suspense } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate, useRouter } from "@tanstack/react-router";
import { useServices } from "../../lib/services";
import {
  addressOf,
  listBreadcrumbs,
  listTrail,
  rowHref,
} from "../../lib/navigation";
import { useParentLanding } from "../../lib/use-parent-landing";
import {
  listQuery,
  groupsQuery,
  columnsQuery,
  collectionViews,
  useLoaded,
  viewsQuery,
  pageAddress,
} from "../../lib/view-data";
import { usePrefetch } from "../../lib/prefetch";
import type {
  ModelConfig,
  ListContext,
  RecordData,
  RecordTrail,
} from "../../lib/view-types";
import { ListToolbar } from "./ListToolbar";
import {
  CollectionView,
  LazyGrouped as GroupedList,
  Workspace,
} from "./CollectionView";
import { ViewSwitcher } from "./ViewSwitcher";
import { SelectionBar, useSelection } from "./Selection";
import { preferencesQuery } from "../../lib/interface-state";
import { patchPreferences } from "../../lib/use-save-preferences";
import { useModelBreadcrumbs } from "../../lib/use-model-breadcrumbs";
import { useWorkspaceLanding } from "../../lib/use-workspace-landing";
import { text } from "./Fields";
import { LazyRecordPage } from "./LazyRecordPage";
import { RecordPager } from "./RecordPager";
import {
  failedBefore,
  refused,
  RequestState,
  useToldFailure,
} from "./RequestState";
import { NotFound } from "../NotFound";
import { ListHeader } from "./ListHeader";
import { ColumnOptions } from "./ColumnOptions";
import { useFoldedTitle, useIsFolded } from "../PageFrame";
import { notify } from "../Toasts";
import { ErrorNotice } from "./ErrorNotice";
import { filterTags } from "./search-holds";
import styles from "./Views.module.css";
import { canCreate } from "./CreateButton";

export function ModelPage({ config }: { config: ModelConfig }) {
  const services = useServices();
  const location = usePageLocation();
  const navigate = useNavigate();
  const router = useRouter();
  const matchesRoute =
    location.pathname === config.route ||
    location.pathname.startsWith(config.route + "/");
  const id = matchesRoute
    ? location.pathname.slice(config.route.length + 1)
    : "";
  const metadata = useQuery({
    ...viewsQuery(config.route.slice(1), services.viewCache),
    // The loader asked: a failure is shown, not asked for again on arrival (0175).
    retryOnMount: false,
  });
  const params = new URLSearchParams(location.searchStr);
  const selection = useSelection(metadata.data?.list.bulk?.key);
  const folded = useIsFolded();
  // A workspace child's own address opens it inside its parent; that page writes the trail.
  const parented = Boolean(
    metadata.data?.workspace_parent && id && id !== "new",
  );
  const pointing = useParentLanding(
    config,
    id,
    parented ? metadata.data?.workspace_parent : undefined,
  );
  // A list with an entry of its own in the menu stands beside its parent's, not under it.
  const inMenu = services.navigation.apps.some((app) =>
    app.items.some((item) => item.route === config.route),
  );
  useModelBreadcrumbs(
    config,
    id,
    // A page this person may not open writes no trail: the trail would name it.
    !parented &&
      (Boolean(metadata.data) ||
        (Boolean(metadata.error) && !refused(metadata.error))),
    // a list that did not load still shows a way back: the landing page is the parent
    (inMenu ? undefined : metadata.data?.workspace_parent) ??
      (metadata.error
        ? { label: "Attention", route: "/attention" }
        : undefined),
  );
  const landing = useWorkspaceLanding(
    config.model,
    id,
    metadata.data?.workspace,
    params.has("view"),
  );
  const offered = collectionViews(metadata.data?.view_mode);
  const switchable = offered.length > 1;
  const preferences = useQuery({
    ...preferencesQuery,
    enabled: switchable,
    retryOnMount: false,
  });
  // The URL wins; the remembered choice for this action is only the default, then the first view.
  const shown =
    [params.get("view"), preferences.data?.action_views?.[config.route]].find(
      (mode) => offered.some((view) => view === mode),
    ) ?? offered[0];
  const view = shown === "card" ? "card" : "list";
  const card = view === "card" ? metadata.data?.card : undefined;
  const columns = useQuery({
    ...columnsQuery(config.model),
    enabled: matchesRoute && !id && Boolean(metadata.data),
    retryOnMount: false,
  });
  const listNode = metadata.data?.list;
  const chosen = columns.data?.columns
    .map((key) => listNode?.children?.find((column) => column.key === key))
    .filter((column): column is import("../../lib/view-types").ViewNode =>
      Boolean(column),
    );
  const list =
    listNode && chosen?.length ? { ...listNode, children: chosen } : listNode;
  const start = Math.max(0, Number(params.get("start") ?? 0) || 0);
  const onList = matchesRoute && !id && Boolean(metadata.data);
  const page = useLoaded(
    listQuery(config.endpoint, location.searchStr),
    onList && !params.has("group_by"),
  );
  const groups = useLoaded(
    groupsQuery(config.endpoint, location.searchStr),
    onList && params.has("group_by"),
  );
  const label =
    services.navigation.apps
      .flatMap((app) => app.items)
      .find((item) => item.route === config.route)?.label ??
    metadata.data?.resource?.label ??
    config.label;
  useFoldedTitle(
    matchesRoute && !id && !refused(metadata.error) ? label : null,
  );
  function change(
    values: Record<string, string | undefined>,
    replace?: boolean,
  ) {
    // While the last change still loads, the screen shows the address before it (0175): build on
    // the newest address of this list, so a filter and then a sort both stay.
    const latest = router.latestLocation;
    const next = new URLSearchParams(
      latest.pathname === location.pathname
        ? latest.searchStr
        : location.searchStr,
    );
    next.delete("cursor");
    next.delete("start");
    if (
      Object.keys(values).some(
        (key) =>
          key !== "expanded" &&
          !key.startsWith("group_cursor.") &&
          !key.startsWith("group_start."),
      )
    ) {
      for (const key of [...next.keys()]) {
        if (key.startsWith("group_cursor.") || key.startsWith("group_start."))
          next.delete(key);
      }
    }
    for (const [key, value] of Object.entries(values)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    void navigate({
      to: config.route,
      replace,
      search: () => Object.fromEntries(next),
      state: {
        ...location.state,
        navigationKind: "menu",
        pointer: false,
        recordTrail: undefined,
      },
    });
  }
  function open(record: RecordData, pointer: boolean, context?: ListContext) {
    const active = (params.get("filter") ?? "").split(",").filter(Boolean);
    const filterLabel = filterTags(
      active,
      metadata.data?.filters.children ?? [],
    )
      .map((tag) => tag.label)
      .join(", ");
    const crumbs = listBreadcrumbs(
      location.state.breadcrumbs,
      label,
      config.route,
      location.href,
      filterLabel ||
        (params.get("search")
          ? `Search: ${params.get("search")!.split("\n").join(", ")}`
          : ""),
    );
    // A workspace child opens inside its parent's workspace, whichever list it was found in.
    const parent = metadata.data?.workspace_parent;
    const trail: RecordTrail = listTrail({
      ...config,
      label,
      listHref: location.href,
      pageHref: context ? config.route + context.search : location.href,
      start: context?.start ?? start,
      index:
        (context?.page ?? page?.data)?.results.findIndex(
          (row) => row.id === record.id,
        ) ?? 0,
      crumbs,
      titleField: metadata.data?.form.title ?? "name",
      routeField: metadata.data?.list.route_field,
      parent:
        parent && record[parent.parent_filter] != null
          ? { route: parent.route, field: parent.parent_filter }
          : undefined,
    });
    const href = rowHref(trail, record);
    const address = addressOf(href);
    void navigate({
      to: address.to,
      search: () =>
        trail.parent || !metadata.data?.workspace
          ? address.search()
          : { view: "workspace" },
      state: {
        navigationKind: "drill-in",
        pointer,
        recordTrail: trail,
        breadcrumbs: [
          ...crumbs,
          {
            label: text(record[trail.titleField!]),
            href,
            recordTrail: trail,
          },
        ],
      },
    });
  }
  const grouped = params.has("group_by");
  const filtered = isFiltered(params, [
    ...(metadata.data?.list.filter_options ?? []),
    ...(metadata.data?.list.address_filters ?? []),
  ]);
  const pending =
    ((grouped ? groups : page)?.isPending ?? true) ||
    (switchable && preferences.isPending);
  const failing = [
    useToldFailure(metadata),
    useToldFailure(columns),
    useToldFailure(grouped ? groups : page),
  ].find(Boolean);
  const error = failing?.error;
  // Without the server's answer there is no list: never draw one that says it is empty.
  const loaded = Boolean((grouped ? groups : page)?.data);
  const prefetchTarget = usePrefetch();
  const prefetch = (record: RecordData) => {
    if (metadata.data?.workspace_parent) return; // its rows open in their parent's workspace
    const address = metadata.data?.list.route_field;
    if (address) prefetchTarget.path(text(record[address]));
    else prefetchTarget.record(config.endpoint, record.id);
  };
  if (!matchesRoute) return null;
  if (!metadata.data && refused(metadata.error)) return <NotFound />;
  if (!metadata.data)
    return (
      <section aria-busy={!error}>
        {/* A loading record is named by its crumb; a heading would repeat the list's name. */}
        {!folded && !id && <h1 className={styles.title}>{label}</h1>}
        <RequestState
          page
          error={error}
          retry={() => void metadata.refetch()}
        />
      </section>
    );
  if (id === "new")
    return canCreate(metadata.data) ? (
      <LazyRecordPage
        config={{ ...config, label }}
        id="new"
        key="new"
        metadata={metadata.data}
      />
    ) : (
      <NotFound
        title={`New ${metadata.data.form.label.toLowerCase()}`}
        list={{ route: config.route, label }}
      >
        {metadata.data.create.reason ?? "A new record cannot be created here."}
      </NotFound>
    );
  if (landing || pointing) return null;
  if (id) {
    const inWorkspace =
      metadata.data.workspace && params.get("view") === "workspace";
    return (
      <>
        {/* A workspace places its own frame once its data is in; its pager waits for that, so a
            click never lands on a pager that is about to move. */}
        {!inWorkspace && (
          <RecordPager titleField={metadata.data.form.title ?? "name"} />
        )}
        {inWorkspace ? (
          <Suspense fallback={null}>
            <Workspace config={config} id={id} metadata={metadata.data} />
          </Suspense>
        ) : (
          <LazyRecordPage
            config={{ ...config, label }}
            id={id}
            metadata={metadata.data}
            key={id}
          />
        )}
      </>
    );
  }
  // of the address whose rows are shown, so the sentence and its button arrive together
  const clearSearch = clearerOf(params, change);
  return (
    <section>
      <ListHeader
        config={config}
        metadata={metadata.data}
        label={label}
        params={params}
      />
      {failing && loaded && (
        <ErrorNotice
          error={failing.error}
          asking={failedBefore(failing)}
          retry={() => failing.refetch()}
        >
          {failing.data
            ? "Could not refresh. Your last data is still shown."
            : undefined}
        </ErrorNotice>
      )}
      <div className={styles.card} data-bare="" aria-busy={pending}>
        <ListToolbar
          viewChoice={
            <ViewSwitcher
              views={offered}
              value={view}
              change={(next) => {
                change({ view: next });
                void patchPreferences(services, {
                  action_views: { [config.route]: next },
                }).then((saved) => {
                  // a refusal puts the old view back in the URL too
                  if (!saved) change({ view });
                });
              }}
            />
          }
          label={label}
          filters={metadata.data.filters.children ?? []}
          params={params}
          page={page?.data}
          groups={metadata.data.list.group_by}
          groupCount={groups?.data?.count}
          model={config.model}
          node={metadata.data.list}
          applySaved={(values, notice) => {
            change(values);
            if (notice) notify(notice, "warning");
          }}
          start={start}
          change={change}
          step={(link, at) => {
            const next = pageAddress(link, config.route, at);
            void navigate({
              to: next.route,
              search: () => next.search,
              state: {
                ...location.state,
                pointer: false,
                navigationKind: "menu",
                recordTrail: undefined,
              },
            });
          }}
        />
        <SelectionBar
          selection={selection}
          label={metadata.data.list.bulk?.label ?? ""}
        />
        <ClearSearch value={clearSearch}>
          {/* A list is its own white card below the bar; cards sit on the page. */}
          <div className={card || !loaded || pending ? undefined : styles.card}>
            {!loaded ? (
              <RequestState
                error={error}
                retry={() => void failing?.refetch()}
              />
            ) : pending ? null : grouped ? (
              groups?.data && (
                <Suspense fallback={null}>
                  <GroupedList
                    card={metadata.data.card}
                    view={view}
                    columnControl={
                      (metadata.data.list.children?.length ?? 0) >= 2 ? (
                        <ColumnOptions
                          model={config.model}
                          columns={metadata.data.list.children ?? []}
                          selected={
                            list?.children?.map((column) => column.key) ?? []
                          }
                        />
                      ) : undefined
                    }
                    recordField={metadata.data.list.children?.[0]?.field}
                    node={list!}
                    page={groups.data}
                    params={params}
                    route={config.route}
                    endpoint={config.endpoint}
                    change={change}
                    open={open}
                    prefetch={prefetch}
                    selection={selection}
                    filtered={filtered}
                  />
                </Suspense>
              )
            ) : (
              <CollectionView
                card={metadata.data.card}
                view={view}
                columnControl={
                  (metadata.data.list.children?.length ?? 0) >= 2 ? (
                    <ColumnOptions
                      model={config.model}
                      columns={metadata.data.list.children ?? []}
                      selected={
                        list?.children?.map((column) => column.key) ?? []
                      }
                    />
                  ) : undefined
                }
                recordField={metadata.data.list.children?.[0]?.field}
                filtered={filtered}
                node={list!}
                rows={page?.data?.results ?? []}
                route={config.route}
                ordering={params.get("ordering") ?? ""}
                sort={(ordering) => change({ ordering })}
                open={open}
                prefetch={prefetch}
                selection={selection}
              />
            )}
          </div>
        </ClearSearch>
      </div>
    </section>
  );
}
