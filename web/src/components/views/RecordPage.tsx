import { useLeaving, usePageLocation } from "../../lib/use-page-location";
import { reportError, later } from "../../lib/error-routing";
import {
  lazy,
  Suspense,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  startTransition,
} from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate, useRouter } from "@tanstack/react-router";
import { useServices } from "../../lib/services";
import { useErrorDialog } from "../../lib/error-dialog";
import { recordInterval } from "../../lib/live";
import { recordQuery, smartButtonSearch } from "../../lib/view-data";
import { useOpenCreate } from "../../lib/use-open-create";
import { usePageCommands } from "../../lib/commands";
import { evaluateDomain } from "../../lib/domains";
import { recordCommands } from "../../lib/record-commands";
import type {
  Look,
  ModelConfig,
  RecordData,
  ViewMetadata,
  ViewNode,
} from "../../lib/view-types";
import { actions } from "./ActionButton";
import { Form as FormView } from "./CollectionView";
import { loadRecordForm } from "./record-form-code";
import { RecordActions } from "./RecordActions";
import { RecordNew } from "./CreateButton";
import { FieldGroup, FieldRow } from "./FieldInput";
import { askedLine, FieldValue, text, views } from "./Fields";
import { ErrorNotice } from "./ErrorNotice";
import { refused, RequestState, useToldFailure } from "./RequestState";
import { NotFound } from "../NotFound";
import { notify, notifyStatus } from "../Toasts";
import { notifyUndo } from "../../lib/notifications";
import { useScanRunning } from "../../lib/use-scan-running";
import { usePhone } from "../../lib/use-phone";
import { useRecentRecord } from "../../lib/use-recent-record";
import { recordName } from "../../lib/record-name";
// with this page, not later: a reset sign-in must never stand without a window over it
import InviteDialog, { type Link } from "./InviteDialog";
import { actionWords } from "../../lib/action-words";
import { writeJSON } from "../../api/client";
import { recordPath } from "../../api/model-path";
import { breadcrumbTrail, rewriteAddress } from "../../lib/navigation";
import {
  focusNextEdit,
  forgetPage,
  holdPage,
  releasePage,
} from "../../lib/redraw";

/** The record says that an operation on it (Verify, Fetch now) or its reading is not over yet. */
const atWork = (record?: RecordData) =>
  Boolean(record?.verifying || record?.fetching || record?.reading);
const RecordFormHost = lazy(later(loadRecordForm));
const ConfirmDialog = lazy(later(() => import("./ConfirmDialog")));
const AdoptDialog = lazy(later(() => import("./AdoptDialog")));
const OperationDialog = lazy(later(() => import("./OperationDialogs")));
const ModuleDialog = lazy(later(() => import("./ModuleDialog")));
const HistoryDialog = lazy(later(() => import("./HistoryDialog")));
const ServerSetupDialog = lazy(later(() => import("./ServerSetupDialog")));
const AllowOperationsDialog = lazy(
  later(() => import("./AllowOperationsDialog")),
);
const ServiceDialog = lazy(later(() => import("./ServiceDialog")));

/** The confirmed verbs that offer Undo, each with the verb that takes it back. */
const REVERSE: Record<string, string> = {
  deactivate: "reactivate",
  archive: "unarchive",
};

function nodesOf(node: ViewNode): ViewNode[] {
  return [node, ...(node.children ?? []).flatMap(nodesOf)];
}
/** The look of the record's status, as its badge takes it: the row's own, or the model's. */
const statusLook = (record: RecordData, form: ViewNode) =>
  (record.status_look as Look | undefined) ??
  nodesOf(form).find((node) => node.field === "status" && node.looks)?.looks?.[
    text(record.status)
  ];
const shows = (node: ViewNode, record: RecordData) =>
  !node.visible || evaluateDomain(node.visible, record);

/** The form's button for a verb, wherever the XML put it: of several, the one the record shows. */
function buttonFor(form: ViewNode, verb: string, record: RecordData) {
  const found = nodesOf(form).filter(
    (node) => node.type === "button" && node.action === verb,
  );
  return found.find((node) => shows(node, record)) ?? found[0];
}

/** The fields a question shows, with the values the page had when it was asked. */
function ConfirmFacts({
  names,
  form,
  record,
}: {
  names: string;
  form: ViewNode;
  record: RecordData;
}) {
  const nodes = nodesOf(form);
  const facts = names
    .split(",")
    .map((name) => nodes.find((node) => node.field === name))
    .filter((node) => node !== undefined)
    // a link to one record is a list
    .filter((node) => {
      const value = record[node.field!];
      return (
        (Array.isArray(value) ? value.length : text(value)) &&
        shows(node, record)
      );
    });
  return (
    <FieldGroup>
      {facts.map((node) => (
        <FieldRow key={node.key} label={node.label} field={false}>
          <FieldValue node={node} record={record} detail />
        </FieldRow>
      ))}
    </FieldGroup>
  );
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
  const phone = usePhone();
  const location = usePageLocation();
  const leaving = useLeaving();
  const router = useRouter();
  const navigate = useNavigate();
  const openCreate = useOpenCreate();
  // A new record is the same declared form, empty and editable, at the record route (0122).
  const creating = id === "new";
  const [editing, setEditing] = useState(creating);
  // New, pressed on a new record, saves it and draws the next one over an empty form.
  const startOver = useRef(() => {});
  const [round, setRound] = useState(0);
  useLayoutEffect(releasePage, [editing]);
  useLayoutEffect(() => forgetPage, []);
  const [dialog, setDialog] = useState<
    "confirm" | "adopt" | "invite" | NonNullable<ViewNode["dialog"]> | null
  >(null);
  // The button waiting for its confirmation (decision 0176, Q8), and the record as the page showed
  // it then: that is what the person confirms, whatever is read while the dialog is open.
  const [confirming, setConfirming] = useState<ViewNode | null>(null);
  const [asked, setAsked] = useState<RecordData | null>(null);
  const [operationVerb, setOperationVerb] = useState("");
  // a link shown once: never in the query cache
  const [signInLink, setSignInLink] = useState<Link | null>(null);
  // A window whose button has gone leaves the focus nowhere: the record's heading takes it,
  // also when a message outlives the window.
  const message = useErrorDialog();
  const opened = useRef(false);
  useEffect(() => {
    if (dialog) opened.current = true;
    if (dialog || message || !opened.current) return;
    opened.current = false;
    // In the next frame: the window gives the focus back in one that was asked for before this
    // one, however late it comes. A timer could come first.
    const wait = requestAnimationFrame(() => {
      const heading = document.querySelector<HTMLElement>("main h1");
      if (document.activeElement !== document.body || !heading) return;
      heading.tabIndex = -1;
      heading.focus();
    });
    return () => cancelAnimationFrame(wait);
  }, [dialog, message]);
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
    retryOnMount: false,
    refetchInterval: (query) =>
      recordInterval(config.model, query.state.data, atWork(query.state.data)),
  });
  const stale = useToldFailure(record);
  // What an operation on the record brought may stand in its related lists too.
  const working = atWork(record.data);
  const wasWorking = useRef(false);
  useEffect(() => {
    if (wasWorking.current && !working)
      void services.queryClient.invalidateQueries({
        queryKey: ["related-records"],
      });
    wasWorking.current = working;
  }, [working, services.queryClient]);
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
    // Inside a workspace, the workspace alone writes the trail.
    if (!compactTitle && crumbs?.at(-1)?.label !== title)
      rewriteAddress(router, location.href, {
        ...location.state,
        breadcrumbs: [
          ...(crumbs?.slice(0, -1) ?? [
            { label: config.label, href: config.route },
          ]),
          { ...crumbs?.at(-1), label: title, href: location.pathname },
        ],
      });
    if (lastStatus.current && lastStatus.current !== data.status)
      notifyStatus(
        `${title} is now ${text(data.status)}.`,
        statusLook(data, metadata.form),
      );
    lastStatus.current = text(data.status);
  }, [
    data,
    metadata.form,
    config.label,
    config.route,
    parent,
    location.href,
    location.pathname,
    location.state,
    router,
    creating,
    editing,
    compactTitle,
    short,
  ]);
  /** New was saved by one of its buttons: the record takes its place, and the button opens from it. */
  async function openFromNew(verb: string, result: RecordData, label: string) {
    const action = metadata.actions.find((item) => item.key === verb);
    if (!action) return;
    const trail = await saved(result);
    const { parameters, search } = smartButtonSearch(action, result);
    void navigate({
      to: action.route,
      search: () => parameters,
      state: {
        pointer: false,
        navigationKind: "breadcrumb",
        breadcrumbs: breadcrumbTrail(trail, {
          label,
          href: action.route + search,
        }),
      },
    });
  }
  async function run(verb: string, fromNew?: RecordData, label = "") {
    if (fromNew) return openFromNew(verb, fromNew, label);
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
            breadcrumbs: breadcrumbTrail(location.state.breadcrumbs ?? [], {
              label: openAction.model.split(".").at(-1) ?? "Records",
              href: openAction.route,
            }),
          },
        });
      return;
    }
    if (!data || !data.actions?.[verb]?.allowed || pending.current) return;
    if (verb === "edit") {
      // the click that leaves the page wins: no form opens on the one being left
      if (leaving) return;
      askedLine.field = label; // "" for Edit itself
      holdPage();
      // With the form's code in (it comes with the page) the form is drawn now, before the next
      // key (`kept` answers `then` at once). Else a transition: the sheet stays meanwhile.
      let ready = false;
      // A load that fails is left to `later`, which draws the form and asks again.
      void loadRecordForm().then(
        () => (ready = true),
        () => {},
      );
      if (ready) setEditing(true);
      else startTransition(() => setEditing(true));
      return;
    }
    if (verb === "send_invitation" || verb === "send_invitation_again") {
      setDialog("invite");
      return;
    }
    const declared = buttonFor(metadata.form, verb, data);
    if (declared?.dialog) {
      setOperationVerb(verb);
      setConfirming(declared);
      setDialog(declared.dialog);
      return;
    }
    if (declared?.destructive || declared?.confirm) {
      setConfirming(declared);
      setAsked(data);
      setDialog("confirm");
      return;
    }
    pending.current = true;
    try {
      const { toast, linked } = await send(verb, data);
      // the window with the link says it all
      if (!linked)
        notify(
          verb === "reactivate" || verb === "unarchive"
            ? actionWords(
                verb,
                "",
                recordName(data, metadata.form.title ?? "name"),
              ).toast
            : verb === "retry"
              ? "Started a new run."
              : verb === "send_test"
                ? "Test email sent."
                : verb === "scan"
                  ? "Scan started."
                  : verb === "verify"
                    ? "Verification started."
                    : verb === "fetch"
                      ? "Fetch started."
                      : "Done.",
          "success",
          toast || undefined,
        );
      await refresh();
    } catch (error) {
      reportError(error);
    } finally {
      pending.current = false;
    }
  }
  /** The verb's own handler, or else the plain call of its action. A link the server answers with
   * is shown to the person who asked: it cannot be fetched again. */
  async function send(verb: string, record: RecordData) {
    const handler = actions.get(verb);
    if (handler)
      return { toast: await handler(record, services, config.endpoint) };
    const answer = await writeJSON<Partial<Link> | undefined>(
      recordPath(config.endpoint, record.id, verb),
      "POST",
      services.startData.csrf_token,
    );
    if (!answer?.activation_url && !answer?.trigger_url) return {};
    setSignInLink(answer as Link);
    return { linked: true };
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
   * verb with a reverse action (REVERSE) offers Undo. */
  async function confirmed(verb: string, name: string, label: string) {
    if (!data) return;
    let linked = false;
    if (verb === "delete")
      await writeJSON(
        recordPath(config.endpoint, data.id),
        "DELETE",
        services.startData.csrf_token,
      );
    else linked = Boolean((await send(verb, asked ?? data)).linked);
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
    const final = buttonFor(metadata.form, verb, data)?.final;
    const reverse = final ? undefined : REVERSE[verb];
    if (reverse)
      notifyUndo(message, {
        undo: () =>
          void (async () => {
            try {
              await actions.get(reverse)?.(data, services, config.endpoint);
              lastStatus.current = "";
              notify(actionWords(reverse, "", name).toast);
              await refresh();
            } catch (error) {
              reportError(error);
            }
          })(),
      });
    else notify(message);
    const read = refresh(verb === "delete" ? here : undefined);
    // A link takes the question's place at once: a reload before it is drawn would lose it.
    if (!linked) await read;
  }
  function leave(href: string, state: Record<string, unknown>) {
    const [path, query = ""] = href.split("?");
    return navigate({
      to: path,
      search: () => Object.fromEntries(new URLSearchParams(query)),
      replace: true,
      state: { navigationKind: "breadcrumb", pointer: false, ...state },
    });
  }
  function stopEditing() {
    holdPage();
    focusNextEdit();
    setEditing(false);
  }
  /** Shows the saved record; of a new one, returns the trail that leads to it. */
  async function saved(result: RecordData) {
    if (!creating) {
      stopEditing();
      notify("Changes saved.");
      return [];
    }
    // not from a person who has gone to a menu of the shell meanwhile
    const at = document.activeElement;
    if (at === document.body || at?.closest("main")) focusNextEdit();
    const crumbs = location.state.breadcrumbs?.slice(0, -1) ?? [];
    const owner = parent && result[parent.parent_filter];
    let trail = crumbs;
    let href = "";
    if (parent && owner != null)
      href = `${parent.route}/${text(owner)}?view=workspace&child=${result.id}`;
    else {
      href = `${config.route}/${result.id}${metadata.workspace ? "?view=workspace" : ""}`;
      trail = [
        ...(crumbs.length
          ? crumbs
          : [{ label: config.label, href: config.route }]),
        { label: recordName(result, metadata.form.title ?? "name"), href },
      ];
    }
    await leave(href, { breadcrumbs: trail });
    // said when the new page is drawn, not over the form that made it
    notify("Record created.");
    return trail;
  }
  function discard() {
    if (!creating) {
      stopEditing();
      return;
    }
    const crumbs = location.state.breadcrumbs?.slice(0, -1) ?? [];
    void leave(crumbs.at(-1)?.href ?? config.route, {
      breadcrumbs: crumbs,
      recordTrail: crumbs.at(-1)?.recordTrail,
    });
  }
  usePageCommands(
    data && !creating && !editing
      ? recordCommands(metadata.form, data, (verb) => void run(verb))
      : [],
  );
  if (!data && refused(record.error)) return <NotFound list={config} />;
  if (!data)
    return (
      <RequestState
        page
        error={record.error}
        retry={() => void record.refetch()}
      />
    );
  const name = recordName(
    data,
    metadata.form.title ?? "name",
    metadata.form.title_context,
  );
  const Override = views.get(config.model);
  // Drawn here and not with the sheet, which Edit and Save draw anew: the menu and the focus on
  // it stay.
  const menuActions = creating
    ? []
    : (metadata.form.children
        ?.find((node) => node.type === "header")
        ?.children?.filter(
          (node) =>
            node.type === "button" &&
            (node.kind === "menu" || (phone && node.phone_menu)) &&
            // while the record is edited, Save and Discard stand in place of these
            !(editing && node.phone_menu) &&
            shows(node, data),
        ) ?? []);
  const formView = (state?: Parameters<typeof FormView>[0]["form"]) => (
    <FormView
      compactTitle={short}
      node={metadata.form}
      record={data}
      declaredActions={metadata.actions}
      run={(...args) => void run(...args)}
      form={state}
      creating={creating}
      model={config.model}
    />
  );
  return (
    <>
      {showNew && (
        <RecordNew
          config={config}
          metadata={metadata}
          press={creating ? () => startOver.current() : undefined}
        />
      )}
      {dialog === "confirm" && confirming && (
        <Suspense fallback={null}>
          <ConfirmDialog
            words={actionWords(confirming.action ?? "", confirming.label, name)}
            label={confirming.label}
            sentence={confirming.confirm ?? ""}
            facts={
              confirming.confirm_fields && (
                <ConfirmFacts
                  names={confirming.confirm_fields}
                  form={metadata.form}
                  record={asked ?? data}
                />
              )
            }
            destructive={Boolean(confirming.destructive)}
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
        <InviteDialog
          config={config}
          record={data}
          again={Boolean(data.actions?.send_invitation_again)}
          close={() => setDialog(null)}
        />
      )}
      {signInLink && dialog !== "confirm" && (
        <InviteDialog
          config={config}
          record={data}
          again={false}
          newSignIn={signInLink}
          close={() => setSignInLink(null)}
        />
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
      {dialog === "allow_operations" && (
        <Suspense fallback={null}>
          <AllowOperationsDialog
            endpoint={config.endpoint}
            record={data}
            close={() => setDialog(null)}
          />
        </Suspense>
      )}
      {dialog === "server_setup" && (
        <Suspense fallback={null}>
          <ServerSetupDialog
            endpoint={config.endpoint}
            verb={operationVerb}
            record={data}
            close={() => {
              setDialog(null);
              // a set-up writes its line while the window is open
              void services.queryClient.invalidateQueries({
                queryKey: ["chatter"],
              });
            }}
          />
        </Suspense>
      )}
      {dialog === "service" && (
        <Suspense fallback={null}>
          <ServiceDialog
            model={config.model}
            endpoint={config.endpoint}
            verb={operationVerb}
            record={data}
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
      {stale && (
        <ErrorNotice error={stale.error} retry={() => stale.refetch()}>
          Could not refresh. Your last data is still shown.
        </ErrorNotice>
      )}
      {menuActions.length > 0 && (
        <RecordActions
          nodes={menuActions}
          record={data}
          run={(verb) => void run(verb)}
        />
      )}
      <Suspense fallback={null}>
        {editing ? (
          <RecordFormHost
            key={round}
            startOver={creating ? startOver : undefined}
            emptied={() => {
              notify("Record created.");
              setRound((last) => last + 1);
            }}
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
