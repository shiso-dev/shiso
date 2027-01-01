import { useId, useState } from "react";
import type { RecordData, ViewNode } from "../../lib/view-types";
import { registry } from "../../lib/registry";
import type { Services } from "../../lib/services";
import styles from "./Views.module.css";
import { ApiError, writeJSON } from "../../api/client";
import { recordPath } from "../../api/model-path";
import { takeFocus } from "../../lib/redraw";
import { usePhone } from "../../lib/use-phone";
import type { ToastLink } from "../../lib/notifications";

/** A refused action keeps its status (U5r2b2): a 5xx carries the server's error ID to the full
 * dialog, any other refusal shows these words in the plain one. */
const refused = (status: number, body: unknown, words: string) =>
  new ApiError(status, status >= 500 ? body : words);

export const actions =
  registry.category<
    (
      record: RecordData,
      services: Services,
      endpoint?: string,
    ) => Promise<void | ToastLink>
  >("button_actions");
actions.add("retry", async (record, services) => {
  const { response, error } = await services.api.POST(
    "/api/v1/models/operations.operation/{id}/actions/{action}",
    { params: { path: { id: String(record.id), action: "retry" } } },
  );
  if (!response.ok)
    throw refused(
      response.status,
      error,
      "Could not retry this operation. Refresh and try again.",
    );
});
actions.add("scan", async (record, services) => {
  const { data, response, error } = await services.api.POST(
    "/api/v1/models/agents.host/{id}/actions/{action}",
    { params: { path: { id: Number(record.id), action: "scan" } } },
  );
  if (!response.ok)
    throw refused(
      response.status,
      error,
      "Could not start the scan. Refresh and try again.",
    );
  const { operation } = data as { operation?: string };
  if (operation)
    return {
      to: `/operations/${operation}`,
      label: "Operation",
      words: "Open the operation",
    };
});

for (const verb of [
  "deactivate",
  "reactivate",
  "archive",
  "unarchive",
] as const)
  actions.add(verb, async (record, services, endpoint) => {
    // The record's own model endpoint: people and clients both declare these verbs.
    if (!endpoint) throw new Error(`${verb} needs the model endpoint`);
    const { response, error } = await services.api.POST(
      recordPath(
        endpoint,
        "{id}",
        "{action}",
      ) as "/api/v1/models/accounts.user/{id}/actions/{action}",
      {
        params: {
          path: { id: Number(record.id), action: verb as "deactivate" },
        },
      },
    );
    if (!response.ok)
      throw refused(
        response.status,
        error,
        `Could not ${verb} this record. Refresh and try again.`,
      );
  });

actions.add("send_test", async (record, services, endpoint) => {
  if (!endpoint) throw new Error("send_test needs the model endpoint");
  const { response, data, error } = await services.api.POST(
    recordPath(
      endpoint,
      "{id}",
      "{action}",
    ) as "/api/v1/models/accounts.user/{id}/actions/{action}",
    {
      params: {
        path: { id: Number(record.id), action: "send_test" as "deactivate" },
      },
    },
  );
  if (!response.ok)
    throw refused(
      response.status,
      error,
      "Could not send the test email. Refresh and try again.",
    );
  const result = data as unknown as { ok?: boolean; error?: string };
  // The server answers 200 with the outcome: a refused mail is the person's to read.
  if (!result?.ok)
    throw new ApiError(
      409,
      `The test email was not sent. ${result?.error ?? "The server gave no reason."}`,
    );
});

// The fingerprint the person compared goes along: the server refuses if the host shows another now.
actions.add("confirm_host", async (record, services, endpoint) => {
  await writeJSON(
    recordPath(endpoint!, record.id, "confirm_host"),
    "POST",
    services.startData.csrf_token,
    { fingerprint: record.offered_fingerprint },
  );
});

// The change the person read goes along: the server refuses if a newer one stands there now.
actions.add("accept_change", async (record, services, endpoint) => {
  await writeJSON(
    recordPath(endpoint!, record.id, "accept_change"),
    "POST",
    services.startData.csrf_token,
    { change: record.open_change_id },
  );
});

actions.add("cancel_change", async (record, services) => {
  const { response, error } = await services.api.POST(
    "/api/v1/models/modules.module/{id}/actions/{action}",
    { params: { path: { id: Number(record.id), action: "cancel_change" } } },
  );
  if (!response.ok)
    throw refused(
      response.status,
      error,
      "Could not cancel this change. Refresh and try again.",
    );
});

export function ActionButton({
  node,
  record,
  run,
}: {
  node: ViewNode;
  record: RecordData;
  run: (verb: string) => void;
}) {
  const reasonId = useId();
  // who has just pressed the button knows why it waits
  const [justPressed, setJustPressed] = useState(false);
  const phone = usePhone();
  if (phone && node.phone_menu) return null; // the gear offers it
  const state = node.open_action
    ? { allowed: true }
    : record.actions?.[node.action ?? ""];
  // one quiet line where the button would stand, when the server says who may
  if (state && "quiet" in state && state.quiet)
    return <span className={styles.muted}>{state.reason}</span>;
  if (!state || state.hidden) return null;
  const allowed = state.allowed;
  return (
    <div
      className={styles.action}
      onMouseEnter={() => setJustPressed(false)}
      onMouseLeave={(event) => {
        if (!event.currentTarget.contains(document.activeElement))
          setJustPressed(false);
      }}
      onBlur={(event) => {
        if (!event.currentTarget.matches(":hover")) setJustPressed(false);
      }}
    >
      <button
        ref={node.action === "edit" ? takeFocus : undefined}
        type="button"
        className={styles.button}
        data-kind={node.kind}
        data-action={node.action}
        aria-disabled={!allowed}
        aria-describedby={!allowed ? reasonId : undefined}
        onClick={() => {
          setJustPressed(allowed);
          if (allowed) run(node.action ?? "");
        }}
      >
        {!node.open_action && ["edit", "approve"].includes(node.action ?? "")
          ? node.label.split(" ")[0]
          : node.label}
      </button>
      {!allowed && (
        <p
          className={styles.reason}
          id={reasonId}
          role="tooltip"
          data-just-pressed={justPressed || undefined}
        >
          {state.reason ?? "This action is not available."}
        </p>
      )}
    </div>
  );
}
