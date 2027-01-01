import { useQueryClient } from "@tanstack/react-query";
import { waitPoll } from "../../lib/limits";
import { UNDER_WAY } from "../../lib/services";
import { useUnderWay } from "../../lib/use-scan-running";
import type { RecordData } from "../../lib/view-types";
import { clock, serviceWord } from "./service-words";
import { RecordLink } from "./RecordLink";
import { object, Status, text } from "./Fields";
import styles from "./Views.module.css";

interface State {
  kind: string;
  text: string;
  /** The warning's words that this line says in more detail. */
  says?: string;
  at: string | null;
  by: string | null;
  href: string | null;
}

/** Today's time alone; of another day, the date too. */
function when(at: string): string {
  const day = new Date(at);
  return day.toDateString() === new Date().toDateString()
    ? clock(at)
    : day.toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
}

/** The state of an Odoo with nothing under way, as the server words it. */
function Resting({ state }: { state: State }) {
  const onPurpose = state.kind === "stopped_on_purpose";
  const time = state.at && when(state.at);
  const link = time && state.href && (
    <RecordLink to={state.href} label={time} />
  );
  if (onPurpose)
    return (
      <>
        <Status
          value=""
          look={{ label: state.text, tone: "neutral", icon: "circle-stop" }}
        />
        {state.by ? ` by ${state.by}` : ""}, {link || time}
      </>
    );
  if (state.href)
    return (
      <RecordLink
        to={state.href}
        label={time ? `${state.text} ${time}` : state.text}
      />
    );
  return <>{time ? `${state.text} ${time}` : state.text}</>;
}

/** Where the Odoo of this record stands: the operation under way, else what the server last saw.
 * The line keeps its place, so nothing on the page moves when it changes. */
export default function ServiceLine({
  model,
  record,
}: {
  model: string;
  record: RecordData;
}) {
  const queryClient = useQueryClient();
  const target = model === "discovery.Resource" ? "resource" : "environment";
  const found = useUnderWay(
    ["service-running", target, record.id],
    {
      [target]: String(record.id),
      domain: JSON.stringify([["state", "in", UNDER_WAY]]),
      ordering: "created_at",
    },
    (rows) => {
      const row = rows.find(
        (one) =>
          text(one.action_type).startsWith("core.service.") &&
          UNDER_WAY.includes(text(one.state)),
      );
      return row && { ...row, id: text(row.id) };
    },
    true,
    () =>
      void queryClient.invalidateQueries({
        predicate: ({ queryKey }) =>
          ["record", "related-records", "chatter"].includes(
            String(queryKey[0]),
          ),
      }),
    // a person waits in front of it: often for the first minute
    (operation) =>
      waitPoll(
        Date.parse(text((operation as { created_at?: unknown }).created_at)),
      ),
  );
  const state = record.odoo_state ? (record.odoo_state as State) : null;
  const alert = object(record.alert);
  // in the warning's colour where the words are the warning's
  const tone =
    state && (state.says ?? state.text) === alert.text
      ? text(alert.tone)
      : state?.kind === "failed"
        ? "danger"
        : undefined;
  return (
    <p
      role="status"
      className={styles.serviceLine}
      data-tone={found ? undefined : tone}
    >
      {found ? (
        <RecordLink to={`/operations/${found.id}`} label={serviceWord(found)} />
      ) : (
        state && <Resting state={state} />
      )}
    </p>
  );
}
