import { useEffect, useRef } from "react";
import { reportError } from "../../lib/error-routing";
import type { RecordData } from "../../lib/view-types";
import { useMarkRead } from "./inbox";

/** "Mark as read" for the ticked rows of the inbox: done at once, there is nothing to ask. */
export default function MarkRead({
  rows,
  close,
  done,
}: {
  rows: RecordData[];
  close: () => void;
  done: () => void;
}) {
  const markRead = useMarkRead();
  const started = useRef(false);
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    markRead({ ids: rows.map((row) => Number(row.id)) }).then(done, (error) => {
      close();
      void reportError(error);
    });
  });
  return null;
}
