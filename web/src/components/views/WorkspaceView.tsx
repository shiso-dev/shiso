import { rewriteAddress } from "../../lib/navigation";
import { usePageLocation } from "../../lib/use-page-location";
import { Suspense, useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate, useRouter } from "@tanstack/react-router";
import { useServices } from "../../lib/services";
import { useScanRunning } from "../../lib/use-scan-running";
import { useOpenCreate } from "../../lib/use-open-create";
import { recordQuery, workspaceQueries } from "../../lib/view-data";
import type {
  ModelConfig,
  ViewMetadata,
  RecordData,
} from "../../lib/view-types";
import { RecordNew } from "./CreateButton";
import { RecordPage } from "./RecordPage";
import { RecordPager } from "./RecordPager";
import { markOf, WorkspacePane } from "./WorkspacePane";
import { refused, RequestState } from "./RequestState";
import { NotFound } from "../NotFound";
import { text } from "./Fields";
import { recordName } from "../../lib/record-name";
import { useRecentRecord } from "../../lib/use-recent-record";
import { useFramePlacement } from "../PageFrame";
import styles from "./Layouts.module.css";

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
  const location = usePageLocation();
  const navigate = useNavigate();
  const router = useRouter();
  const [filter, setFilter] = useState("");
  const placeFrame = useFramePlacement();
  const spec = metadata.workspace!;
  const params = new URLSearchParams(location.searchStr);
  const parent = useQuery({
    ...recordQuery(config.endpoint, id),
    retryOnMount: false,
  });
  useRecentRecord(config.route, id, Boolean(parent.data));
  const [childrenQuery, childViewsQuery] = workspaceQueries(
    services,
    spec,
    config.model,
    id,
  );
  const children = useQuery({ ...childrenQuery, retryOnMount: false });
  // Whether a scan of this server is waiting or running; a finished one refreshes the workspace.
  const scanning = useScanRunning(
    config.endpoint,
    id,
    Boolean(spec.scan_group),
    spec.resource.endpoint,
  );
  const childMetadata = useQuery({
    ...childViewsQuery,
    retryOnMount: false,
  });
  // A declared group list is the whole pane. Problems come first: the declared rank field, else
  // the rank of what the problem field says is wrong.
  const rank = (row: RecordData) =>
    spec.rank
      ? Number(row[spec.rank] ?? 9)
      : (markOf(row, spec.problem)?.rank ?? Number.MAX_SAFE_INTEGER);
  const requested = params.get("child");
  // the opened record, which a Save fills with its answer before the list is read again
  const opened = useQuery({
    ...recordQuery(spec.resource.endpoint, requested ?? ""),
    enabled: false,
  });
  // Its row says what it says, group too, while it is newer than the list; the order is the list's.
  const newest = (row: RecordData) =>
    String(row.id) === requested &&
    opened.data &&
    opened.dataUpdatedAt >= children.dataUpdatedAt
      ? { ...row, ...opened.data }
      : row;
  const rows = [...(children.data?.results ?? [])]
    .sort(
      (a, b) =>
        rank(a) - rank(b) ||
        text(a[spec.title]).localeCompare(text(b[spec.title])),
    )
    .map(newest)
    .filter(
      (row) =>
        !spec.groups.length || spec.groups.includes(text(row[spec.group_by])),
    );
  useEffect(() => {
    setFilter("");
  }, [id]);
  useEffect(() => {
    if (rows.length <= 8) setFilter("");
  }, [rows.length]);
  // No child chosen: the right column is the parent's own form (decision 0120).
  const selected = requested
    ? rows.find((row) => String(row.id) === requested)
    : undefined;
  // Its words, not the row: a row newer than the list is a new object in every draw, and the
  // trail would be written again each time while the old address is still the one shown.
  const selectedName =
    selected &&
    recordName(
      selected,
      spec.title,
      childMetadata.data?.form.title_context,
      true,
    );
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
    // The pager belongs to the step the list opened: the child when one is shown.
    const own = index >= 0 && !trail[index].href.includes("child=");
    const breadcrumbs = [
      ...prefix,
      {
        label: recordName(
          parent.data,
          metadata.form.title ?? "name",
          metadata.form.title_context,
          true,
        ),
        href: `${location.pathname}?view=workspace`,
        recordTrail:
          selectedName !== undefined
            ? own
              ? trail[index].recordTrail
              : undefined
            : location.state.recordTrail,
      },
      ...(selectedName !== undefined
        ? [
            {
              label: selectedName,
              href: location.href,
              recordTrail: location.state.recordTrail,
            },
          ]
        : []),
    ];
    if (JSON.stringify(breadcrumbs) !== JSON.stringify(trail))
      rewriteAddress(router, location.href, { ...location.state, breadcrumbs });
  }, [
    parent.data,
    selectedName,
    metadata.form.title,
    metadata.form.title_context,
    config.label,
    config.route,
    location.href,
    location.pathname,
    location.state,
    router,
  ]);
  function choose(child: string, replace = false) {
    void navigate({
      to: location.pathname,
      search: () => ({
        ...Object.fromEntries(params),
        view: "workspace",
        child,
      }),
      // the open tab stays, where the next record has it
      hash: location.hash.replace(/^#/, ""),
      replace,
      state: {
        ...location.state,
        recordTrail: undefined,
        navigationKind: "context",
      },
      // the router leaves the page where it is when the address names a tab
    }).then(() => window.scrollTo(0, 0));
  }
  const error = parent.error ?? children.error ?? childMetadata.error;
  if (!parent.data && refused(parent.error)) return <NotFound />;
  if (!parent.data || !children.data || !childMetadata.data)
    return (
      <RequestState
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
  // A server never scanned says so where its findings would be (needs `scanned`); its scan is a
  // button of the form header.
  const scan =
    spec.scan_group && (parent.data.scanned === false || scanning)
      ? { group: spec.scan_group, started: scanning }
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
        {/* no box of its own: the line sticks while its column lasts */}
        <div className={styles.frameSlot} ref={placeFrame} />
        <RecordPager titleField={metadata.form.title ?? "name"} />
        <RecordNew config={config} metadata={metadata} />
        {selected ? (
          <Suspense fallback={null}>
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
          <Suspense fallback={null}>
            <RecordPage
              compactTitle
              showNew={false}
              // not the bare id, which the child with that number has
              key={`parent-${id}`}
              watchScan={false}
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
