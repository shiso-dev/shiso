import { usePageLocation } from "../../lib/use-page-location";
import { reportError } from "../../lib/error-routing";
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate, useRouter } from "@tanstack/react-router";
import { pollInterval, useServices } from "../../lib/services";
import { recordQuery } from "../../lib/view-data";
import { useOpenCreate } from "../../lib/use-open-create";
import { usePageCommands } from "../../lib/commands";
import { recordCommands } from "../../lib/record-commands";
import type {
  ModelConfig,
  RecordData,
  ViewMetadata,
  ViewNode,
} from "../../lib/view-types";
import { actions } from "./ActionButton";
import { Form as FormView } from "./CollectionView";
import { RecordNew } from "./CreateButton";
import { text, views } from "./Fields";
import styles from "./Views.module.css";
import { ErrorNotice } from "./ErrorNotice";
import { errorTitle, RequestState } from "./RequestState";
import { notify, notifyStatus } from "../Toasts";
import { notifyUndo } from "../../lib/notifications";
import { useScanRunning } from "../../lib/use-scan-running";
import { useRecentRecord } from "../../lib/use-recent-record";
import { recordName } from "../../lib/record-name";
import { actionWords } from "../../lib/action-words";
import { writeJSON } from "../../api/client";
import { recordPath } from "../../api/model-path";

const RecordFormHost = lazy(() =>
  import("./RecordForm").then((module) => ({ default: module.RecordFormHost })),
);
const ConfirmDialog = lazy(() => import("./ConfirmDialog"));
const AdoptDialog = lazy(() => import("./AdoptDialog"));
const InviteDialog = lazy(() => import("./InviteDialog"));
const OperationDialog = lazy(() => import("./OperationDialogs"));
const ModuleDialog = lazy(() => import("./ModuleDialog"));
const HistoryDialog = lazy(() => import("./HistoryDialog"));

/** The form's button for a verb, wherever the XML put it. */
function buttonFor(node: ViewNode, verb: string): ViewNode | undefined {
  if (node.type === "button" && node.action === verb) return node;
  for (const child of node.children ?? []) {
    const found = buttonFor(child, verb);
    if (found) return found;
  }
}

export function RecordPage({
  config,
  id,
  metadata,
  compactTitle = false,
  showNew = true,
  watchScan = true,
}: {
  config: ModelConfig;
  id: string;
  metadata: ViewMetadata;
  compactTitle?: boolean;
  /** A workspace draws its own New (the workspace model's), not its selected child's. */
  showNew?: boolean;
  /** The server form follows its scan, so Scan is allowed again when it ends; a workspace does it. */
  watchScan?: boolean;
}) {
  const services = useServices();
  const location = usePageLocation();
  const router = useRouter();
  const navigate = useNavigate();
  const openCreate = useOpenCreate();
  // A new record is the same declared form, empty and editable, at the record route (0122).
  const creating = id === "new";
  const [editing, setEditing] = useState(creating);
  const [dialog, setDialog] = useState<
    "confirm" | "adopt" | "invite" | "operation" | "module" | "history" | null
  >(null);
  // The destructive button waiting for its confirmation (decision 0176, Q8).
  const [confirming, setConfirming] = useState<ViewNode | null>(null);
  const [operationVerb, setOperationVerb] = useState("");
  // Set once the record is deleted, so leaving does not try to save it first.
  const released = useRef(false);
  // A deleted record stays drawn while the list loads, so it is not read again (it would be a 404);
  // its cache entry goes once the page has gone.
  const [gone, setGone] = useState(false);
  const { queryClient } = services;
  useEffect(
    () => () => {
      if (released.current)
        queryClient.removeQueries({
          queryKey: ["record", config.endpoint, String(id)],
        });
    },
    [queryClient, config.endpoint, id],
  );
  const prefill = useMemo<RecordData>(
    () =>
      creating
        ? {
            id: "new",
            ...Object.fromEntries(new URLSearchParams(location.searchStr)),
            ...location.state.prefill,
          }
        : { id },
    [creating, id, location.searchStr, location.state.prefill],
  );
  const pending = useRef(false);
  const lastStatus = useRef("");
  const record = useQuery({
    ...recordQuery(config.endpoint, id),
    enabled: !creating && !gone,
    refetchInterval: (query) =>
      config.model === "operations.Operation"
        ? pollInterval("operation", text(query.state.data?.state))
        : false,
  });
  useScanRunning(
    config.endpoint,
    id,
    watchScan && !creating && Boolean(metadata.workspace?.scan_group),
  );
  const data = creating ? prefill : record.data;
  // A workspace child's trail names its parent, so its own title drops the parent's name.
  const parent = metadata.workspace_parent;
  const short =
    compactTitle ||
    Boolean(parent && data && text(data[`${parent.parent_filter}_name`]));
  useRecentRecord(config.route, id, Boolean(data) && !creating);
  useEffect(() => {
    if (
      !data ||
      creating ||
      editing ||
      !location.pathname.startsWith(config.route + "/")
    )
      return;
    const title = recordName(
      data,
      metadata.form.title ?? "name",
      metadata.form.title_context,
      short,
    );
    const crumbs = location.state.breadcrumbs;
    // A workspace child's default trail is parent-first: Projects / <project> / <environment>.
    const parentName = parent ? text(data[`${parent.parent_filter}_name`]) : "";
    if (compactTitle) {
      // Inside a workspace: the workspace alone writes the trail.
    } else if (parent && parentName && crumbs?.[0]?.href === config.route) {
      const trail = [
        { label: parent.label, href: parent.route },
        {
          label: parentName,
          href: `${parent.route}/${text(data[parent.parent_filter])}?view=workspace`,
        },
        { label: title, href: location.pathname },
      ];
      if (JSON.stringify(trail) !== JSON.stringify(crumbs))
        router.history.replace(location.href, {
          ...location.state,
          breadcrumbs: trail,
        });
    } else if (crumbs?.at(-1)?.label !== title)
      router.history.replace(location.href, {
        ...location.state,
        breadcrumbs: [
          ...(crumbs?.slice(0, -1) ?? [
            { label: config.label, href: config.route },
          ]),
          { label: title, href: location.pathname },
        ],
      });
    if (lastStatus.current && lastStatus.current !== data.status)
      notifyStatus(`${title} is now ${text(data.status)}.`);
    lastStatus.current = text(data.status);
  }, [
    data,
    metadata.form.title,
    metadata.form.title_context,
    config.label,
    config.route,
    parent,
    location.href,
    location.pathname,
    location.state,
    router.history,
    creating,
    editing,
    compactTitle,
    short,
  ]);
  async function run(verb: string) {
    const openAction = metadata.actions.find((action) => action.key === verb);
    if (data && openAction) {
      if (openAction.view === "create") openCreate(openAction, data);
      else if (openAction.view === "adopt") setDialog("adopt");
      else
        void navigate({
          to: openAction.route,
          search: () =>
            Object.fromEntries(
              Object.entries(openAction.parameters).map(([key, value]) => [
                key,
                value.startsWith("$") ? text(data[value.slice(1)]) : value,
              ]),
            ),
          state: {
            breadcrumbs: [
              ...(location.state.breadcrumbs ?? []),
              {
                label: openAction.model.split(".").at(-1) ?? "Records",
                href: openAction.route,
              },
            ],
          },
        });
      return;
    }
    if (!data || !data.actions?.[verb]?.allowed || pending.current) return;
    if (verb === "edit") {
      setEditing(true);
      return;
    }
    if (verb === "send_invitation" || verb === "send_invitation_again") {
      setDialog("invite");
      return;
    }
    const declared = buttonFor(metadata.form, verb);
    if (declared?.dialog) {
      setOperationVerb(verb);
      setConfirming(declared);
      setDialog(declared.dialog);
      return;
    }
    if (declared?.destructive) {
      setConfirming(declared);
      setDialog("confirm");
      return;
    }
    const handler = actions.get(verb);
    if (!handler) return;
    pending.current = true;
    try {
      await handler(data, services, config.endpoint);
      notify(
        verb === "reactivate"
          ? `${text(data.display_name)} was reactivated.`
          : verb === "retry"
            ? "Started a new run."
            : verb === "send_test"
              ? "Test email sent."
              : verb === "scan"
                ? "Scan started."
                : "Done.",
      );
      await refresh();
    } catch (error) {
      reportError(error);
    } finally {
      pending.current = false;
    }
  }
  /** Lists keep data for STALE_FRESH_MS (U5r3a): refresh them too, as a form save does. After a
   * deletion, not the record nor its chatter, which are still drawn: reading them would be a 404. */
  function refresh(deleted?: string[]) {
    return services.queryClient.invalidateQueries({
      predicate: ({ queryKey }) =>
        queryKey[0] !== "views" &&
        !(
          deleted &&
          (String(queryKey[0]).startsWith("chatter") ||
            deleted.every((part, i) => queryKey[i] === part))
        ),
    });
  }
  /** A confirmed destructive verb: send it, refresh, and name the record in a toast. Only a
   * verb with a reverse action (deactivate) offers Undo. */
  async function confirmed(verb: string, name: string, label: string) {
    if (!data) return;
    const csrf = services.startData.csrf_token;
    const handler = actions.get(verb);
    if (verb === "delete")
      await writeJSON(recordPath(config.endpoint, data.id), "DELETE", csrf);
    else if (handler) await handler(data, services, config.endpoint);
    else
      await writeJSON(recordPath(config.endpoint, data.id, verb), "POST", csrf);
    const here = ["record", config.endpoint, String(data.id)];
    // The refetch below changes the status: the toast names the action, not that change.
    lastStatus.current = "";
    const message = actionWords(verb, label, name).toast;
    if (verb === "delete") {
      setGone(true); // the unmount effect removes its cache entry (0175: it stays drawn till then)
      released.current = true;
      void navigate({
        to: config.route,
        search: {},
        state: {
          recordTrail: undefined,
          breadcrumbs: [{ label: config.label, href: config.route }],
        },
      });
    }
    if (verb === "deactivate")
      notifyUndo(message, {
        undo: () =>
          void (async () => {
            try {
              await actions.get("reactivate")?.(
                data,
                services,
                config.endpoint,
              );
              lastStatus.current = "";
              notify(`${name} was reactivated.`);
              await refresh();
            } catch (error) {
              reportError(error);
            }
          })(),
      });
    else notify(message);
    await refresh(verb === "delete" ? here : undefined);
  }
  function leave(href: string, state: Record<string, unknown>) {
    const [path, query = ""] = href.split("?");
    void navigate({
      to: path,
      search: () => Object.fromEntries(new URLSearchParams(query)),
      replace: true,
      state: { navigationKind: "breadcrumb", pointer: false, ...state },
    });
  }
  function saved(result: RecordData) {
    if (!creating) {
      setEditing(false);
      notify("Changes saved.");
      return;
    }
    const crumbs = location.state.breadcrumbs?.slice(0, -1) ?? [];
    const owner = parent && result[parent.parent_filter];
    if (parent && owner != null)
      leave(
        `${parent.route}/${text(owner)}?view=workspace&child=${result.id}`,
        { breadcrumbs: crumbs },
      );
    else {
      const href = `${config.route}/${result.id}${metadata.workspace ? "?view=workspace" : ""}`;
      leave(href, {
        breadcrumbs: [
          ...(crumbs.length
            ? crumbs
            : [{ label: config.label, href: config.route }]),
          { label: recordName(result, metadata.form.title ?? "name"), href },
        ],
      });
    }
    notify("Record created.");
  }
  function discard() {
    if (!creating) {
      setEditing(false);
      return;
    }
    const crumbs = location.state.breadcrumbs?.slice(0, -1) ?? [];
    leave(crumbs.at(-1)?.href ?? config.route, { breadcrumbs: crumbs });
  }
  usePageCommands(
    data && !creating && !editing
      ? recordCommands(metadata.form, data, (verb) => void run(verb))
      : [],
  );
  if (!data)
    return (
      <section>
        {record.error && (
          <h1 className={styles.title}>{errorTitle(record.error)}</h1>
        )}
        <RequestState
          error={record.error}
          retry={() => void record.refetch()}
        />
      </section>
    );
  const name = recordName(
    data,
    metadata.form.title ?? "name",
    metadata.form.title_context,
  );
  const Override = views.get(config.model);
  const formView = (state?: Parameters<typeof FormView>[0]["form"]) => (
    <FormView
      compactTitle={short}
      node={metadata.form}
      record={data}
      declaredActions={metadata.actions}
      run={(verb) => void run(verb)}
      form={state}
      creating={creating}
      model={config.model}
    />
  );
  return (
    <>
      {showNew && !creating && (
        <RecordNew config={config} metadata={metadata} />
      )}
      {dialog === "confirm" && confirming && (
        <Suspense fallback={null}>
          <ConfirmDialog
            words={actionWords(confirming.action ?? "", confirming.label, name)}
            label={confirming.label}
            sentence={confirming.confirm ?? ""}
            confirm={() =>
              confirmed(confirming.action ?? "", name, confirming.label)
            }
            close={() => setDialog(null)}
          />
        </Suspense>
      )}
      {dialog === "adopt" && (
        <Suspense fallback={null}>
          <AdoptDialog
            project={{ id: Number(data.id) }}
            close={() => setDialog(null)}
            done={() => setDialog(null)}
          />
        </Suspense>
      )}
      {dialog === "invite" && (
        <Suspense fallback={null}>
          <InviteDialog
            config={config}
            record={data}
            again={Boolean(data.actions?.send_invitation_again)}
            close={() => setDialog(null)}
          />
        </Suspense>
      )}
      {dialog === "module" && (
        <Suspense fallback={null}>
          <ModuleDialog
            verb={operationVerb}
            sentence={confirming?.confirm ?? ""}
            config={config}
            record={data}
            close={() => setDialog(null)}
          />
        </Suspense>
      )}
      {dialog === "history" && (
        <Suspense fallback={null}>
          <HistoryDialog
            sentence={confirming?.confirm ?? ""}
            config={config}
            record={data}
            name={name}
            close={() => setDialog(null)}
          />
        </Suspense>
      )}
      {dialog === "operation" && (
        <Suspense fallback={null}>
          <OperationDialog
            verb={operationVerb}
            record={data}
            endpoint={config.endpoint}
            close={() => setDialog(null)}
          />
        </Suspense>
      )}
      {record.isError && (
        <ErrorNotice error={record.error} retry={() => void record.refetch()}>
          Could not refresh. Your last data is still shown.
        </ErrorNotice>
      )}
      <Suspense fallback={null}>
        {editing ? (
          <RecordFormHost
            config={config}
            metadata={metadata}
            record={creating ? undefined : data}
            defaults={prefill}
            released={released}
            saved={saved}
            discard={discard}
          >
            {(state) => formView(state)}
          </RecordFormHost>
        ) : Override ? (
          <Override metadata={metadata} record={data} />
        ) : (
          formView()
        )}
      </Suspense>
    </>
  );
}
