import { reportError } from "../../lib/error-routing";
import { Suspense, useEffect, useRef, useState } from "react";
import { lastInputWasPointer } from "../../lib/input-modality";
import { useQuery } from "@tanstack/react-query";
import { useLocation, useNavigate, useRouter } from "@tanstack/react-router";
import { refetching } from "../../lib/background";
import { useServices } from "../../lib/services";
import { useOpenCreate } from "../../lib/use-open-create";
import { loadViews, listQuery, recordQuery } from "../../lib/view-data";
import type {
  ListPage,
  ModelConfig,
  ViewMetadata,
  RecordData,
} from "../../lib/view-types";
import { RecordNew } from "./CreateButton";
import { actions } from "./ActionButton";
import { notify } from "../Toasts";
import { RecordPage } from "./RecordPage";
import { WorkspacePane } from "./WorkspacePane";
import { RequestState } from "./RequestState";
import { Skeleton } from "./Skeleton";
import { text } from "./Fields";
import { recordName } from "../../lib/record-name";
import { useRecentRecord } from "../../lib/use-recent-record";
import { useFramePlacement } from "../PageFrame";
import styles from "./Layouts.module.css";
import { POLL_OPERATION_MS, STALE_SLOW_MS } from "../../lib/limits";
import { modelRoute } from "../../api/model-path";

function urgency(row: RecordData, field: string) {
  const status = (row[field] as { freshness?: string } | undefined)?.freshness;
  return status === "offline"
    ? 0
    : status === "stale"
      ? 1
      : status === "unknown"
        ? 2
        : 3;
}
export default function WorkspaceView({
  config,
  id,
  metadata,
}: {
  config: ModelConfig;
  id: string;
  metadata: ViewMetadata;
}) {
  const services = useServices();
  const openCreate = useOpenCreate();
  const location = useLocation();
  const navigate = useNavigate();
  const router = useRouter();
  const [filter, setFilter] = useState("");
  const placeFrame = useFramePlacement();
  const spec = metadata.workspace!;
  const params = new URLSearchParams(location.searchStr);
  const parent = useQuery(recordQuery(config.endpoint, id));
  useRecentRecord(config.route, id, Boolean(parent.data));
  const children = useQuery({
    ...listQuery(
      spec.resource.endpoint,
      `?${new URLSearchParams({ [spec.parent_filter]: id, page_size: "100" })}`,
    ),
    queryKey: [
      "list",
      spec.resource.endpoint,
      "workspace",
      config.model,
      spec.parent_filter,
      id,
    ],
    queryFn: async (context) => {
      // Follow scoped cursor pages; keep aggregates separate from ordinary page caches.
      let url: string | null =
        `${spec.resource.endpoint}?${new URLSearchParams({ [spec.parent_filter]: id, page_size: "100" })}`;
      const rows: RecordData[] = [];
      while (url) {
        const page: import("../../lib/view-types").ListPage =
          await services.data.read(url, refetching(context));
        rows.push(...page.results);
        url = page.next;
      }
      return { count: rows.length, next: null, previous: null, results: rows };
    },
  });
  // Whether a discovery scan of this server is waiting or running, read from its operations so
  // it survives a reload (decision 0127). A finished scan refreshes the workspace.
  const scanning = useQuery({
    queryKey: ["scan-running", id],
    queryFn: async (context) => {
      const page: ListPage = await services.data.read(
        `${modelRoute("operations.operation")}?${new URLSearchParams({ host: id, action_type: "host.discover", ordering: "-created_at", page_size: "1" })}`,
        refetching(context),
      );
      return ["Queued", "Running"].includes(text(page.results[0]?.status));
    },
    enabled: Boolean(spec.scan_action),
    refetchInterval: (query) => (query.state.data ? POLL_OPERATION_MS : false),
  });
  const wasScanning = useRef(false);
  useEffect(() => {
    if (wasScanning.current && scanning.data === false) {
      void services.queryClient.invalidateQueries({
        queryKey: ["list", spec.resource.endpoint],
      });
      void services.queryClient.invalidateQueries({
        queryKey: ["record", config.endpoint, id],
      });
    }
    wasScanning.current = Boolean(scanning.data);
  }, [scanning.data]);
  const childMetadata = useQuery({
    queryKey: ["views", spec.model],
    queryFn: () => loadViews(spec.model, services.viewCache),
    staleTime: STALE_SLOW_MS,
  });
  // A declared group list is the whole pane. Problems come first: the declared rank field, else
  // the freshness of the problem field.
  const rank = (row: RecordData) =>
    spec.rank ? Number(row[spec.rank] ?? 9) : urgency(row, spec.problem);
  const rows = [...(children.data?.results ?? [])]
    .filter(
      (row) =>
        !spec.groups.length || spec.groups.includes(text(row[spec.group_by])),
    )
    .sort(
      (a, b) =>
        rank(a) - rank(b) ||
        text(a[spec.title]).localeCompare(text(b[spec.title])),
    );
  useEffect(() => {
    setFilter("");
  }, [id]);
  useEffect(() => {
    if (rows.length <= 8) setFilter("");
  }, [rows.length]);
  const requested = params.get("child");
  // No child chosen: the right column is the parent's own form (decision 0120).
  const selected = requested
    ? rows.find((row) => String(row.id) === requested)
    : undefined;
  useEffect(() => {
    if (!parent.data) return;
    const trail = location.state.breadcrumbs ?? [
      { label: config.label, href: config.route },
    ];
    const index = trail.findIndex(
      (crumb) =>
        new URL(crumb.href, window.location.origin).pathname ===
        location.pathname,
    );
    const prefix = index >= 0 ? trail.slice(0, index) : trail;
    const breadcrumbs = [
      ...prefix,
      {
        label: text(parent.data[metadata.form.title ?? "name"]),
        href: `${location.pathname}?view=workspace`,
      },
      ...(selected
        ? [
            {
              label: recordName(
                selected,
                spec.title,
                childMetadata.data?.form.title_context,
                true,
              ),
              href: location.href,
            },
          ]
        : []),
    ];
    if (JSON.stringify(breadcrumbs) !== JSON.stringify(trail))
      router.history.replace(location.href, { ...location.state, breadcrumbs });
  }, [parent.data, selected?.id, location.href, childMetadata.data]);
  function choose(child: string, replace = false) {
    void navigate({
      to: location.pathname,
      search: () => ({
        ...Object.fromEntries(params),
        view: "workspace",
        child,
      }),
      replace,
      state: {
        ...location.state,
        recordTrail: undefined,
        navigationKind: "context",
        pointer: lastInputWasPointer(),
      },
    });
  }
  async function startScan() {
    try {
      await actions.get(spec.scan_action)!(parent.data!, services);
      await scanning.refetch();
      notify("Scan started.");
    } catch (failure) {
      reportError(failure);
    }
  }
  const error = parent.error ?? children.error ?? childMetadata.error;
  if (!parent.data || !children.data || !childMetadata.data)
    return (
      <RequestState
        label="workspace"
        shape="workspace"
        buttons
        error={error}
        retry={() => {
          void parent.refetch();
          void children.refetch();
          void childMetadata.refetch();
        }}
      />
    );
  const title = text(parent.data[metadata.form.title ?? "name"]);
  // The "+" on a group opens the child's own form with the parent and the group preset (0122),
  // when the child's create rule allows it.
  const add =
    spec.create_in_group && childMetadata.data.create.allowed
      ? (group: string) =>
          openCreate(
            {
              route: spec.resource.route,
              parameters: { [spec.parent_filter]: "$id" },
            },
            parent.data,
            { [spec.group_by]: group },
          )
      : undefined;
  // A server never scanned offers its scan where its findings would be (needs `scanned`).
  const scanAction = spec.scan_action
    ? parent.data.actions?.[spec.scan_action]
    : undefined;
  const scan =
    spec.scan_group && (parent.data.scanned === false || scanning.data)
      ? {
          group: spec.scan_group,
          label: spec.scan_label,
          allowed: Boolean(scanAction?.allowed),
          started: Boolean(scanning.data),
          run: () => void startScan(),
        }
      : undefined;
  // A long group links to the full list, filtered by this server (decision 0127).
  const moreAction = metadata.actions.find((a) => a.key === spec.more_action);
  const moreCount = rows.filter(
    (row) => text(row[spec.group_by]) === spec.more_group,
  ).length;
  const more =
    moreAction && moreCount > spec.more_after
      ? (() => {
          const parameters = Object.fromEntries(
            Object.entries(moreAction.parameters).map(([key, value]) => [
              key,
              value.startsWith("$") ? text(parent.data[value.slice(1)]) : value,
            ]),
          );
          return {
            group: spec.more_group,
            label: spec.more_label,
            count: moreCount,
            shown: spec.more_after,
            to: moreAction.route,
            parameters,
            crumb: {
              label:
                services.navigation.apps
                  .flatMap((app) => app.items)
                  .find((item) => item.route === moreAction.route)?.label ??
                moreAction.route.slice(1),
              href: `${moreAction.route}?${new URLSearchParams(parameters)}`,
            },
          };
        })()
      : undefined;
  return (
    <section className={styles.workspace} aria-label={`${title} workspace`}>
      <div className={styles.workspaceContent} data-workspace-content>
        <div ref={placeFrame} />
        <RecordNew config={config} metadata={metadata} />
        {selected ? (
          <Suspense fallback={<Skeleton shape="form" />}>
            <RecordPage
              compactTitle
              showNew={false}
              key={selected.id}
              config={spec.resource}
              id={String(selected.id)}
              metadata={childMetadata.data}
            />
          </Suspense>
        ) : requested ? (
          <p role="status">This item is unavailable in this workspace.</p>
        ) : (
          <Suspense fallback={<Skeleton shape="form" />}>
            <RecordPage
              compactTitle
              showNew={false}
              key="parent"
              config={config}
              id={id}
              metadata={metadata}
            />
          </Suspense>
        )}
      </div>
      <WorkspacePane
        spec={spec}
        childLabel={childMetadata.data.form.label}
        context={childMetadata.data.form.title_context}
        rows={rows}
        selected={selected}
        filter={filter}
        setFilter={setFilter}
        choose={choose}
        add={add}
        scan={scan}
        more={more}
      />
    </section>
  );
}
