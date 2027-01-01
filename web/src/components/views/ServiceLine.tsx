import { useQueryClient } from "@tanstack/react-query";
import { waitPoll } from "../../lib/limits";
import { UNDER_WAY } from "../../lib/services";
import { useUnderWay } from "../../lib/use-scan-running";
import type { RecordData } from "../../lib/view-types";
import { serviceWord } from "./service-words";
import { RecordLink } from "./RecordLink";
import { text } from "./Fields";
import styles from "./Views.module.css";

/** Where the restart, start or stop of this record stands, while there is one. The line keeps its
 * place, so nothing on the page moves when it comes and goes. */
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
  return (
    <p className={styles.serviceLine}>
      {found && (
        <RecordLink to={`/operations/${found.id}`} label={serviceWord(found)} />
      )}
    </p>
  );
}
