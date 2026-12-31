import { useEffect, useRef, useState, type DragEvent } from "react";
import { ApiError } from "../../api/client";
import { threadPath } from "../../api/model-path";
import { Button } from "../../components/ui/Button";
import { ErrorNotice } from "../../components/views/ErrorNotice";
import { failedBefore } from "../../components/views/RequestState";
import views from "../../components/views/Views.module.css";
import type { RecordData, ViewNode } from "../../lib/view-types";
import { createIntent } from "../../lib/intent";
import { Composer, type Draft } from "./Composer";
import { EntryItem } from "./EntryItem";
import { useMarkRead } from "./inbox";
import {
  dayOf,
  useDraft,
  useThread,
  type Entry,
  type PostKind,
} from "./thread";
import styles from "./Chatter.module.css";

let files = 0;

/** A record that is not saved yet has no history: the card stands in its place, its buttons off. */
export default function Chatter(props: Parameters<typeof Thread>[0]) {
  if (props.record.id !== "new") return <Thread {...props} />;
  return (
    <section
      className={`${views.card} ${styles.chatter}`}
      aria-label="Record history"
    >
      <div className={styles.top}>
        <Button kind="primary" isDisabled>
          Send message
        </Button>
        <Button isDisabled>Log note</Button>
      </div>
      <p className={views.muted}>Messages start when the record is saved.</p>
    </section>
  );
}

/** The messages, notes and tracked changes of one record, with the box to add to them. */
function Thread({
  record,
  model = "",
}: {
  node: ViewNode;
  record: RecordData;
  model?: string;
}) {
  const path = threadPath(model, record.id);
  const thread = useThread(path);
  const [draft, setDraft] = useDraft<Draft>(path, ({ body, files }) =>
    Boolean(body.trim() || files.length),
  );
  const [focus, setFocus] = useState(false);
  const top = useRef<HTMLDivElement>(null);
  const writing = draft?.open ? draft.kind : null;
  // The rights went, or the record: what was read before does not stay on the screen.
  const gone = thread.error instanceof ApiError && thread.error.status === 404;
  const data = gone ? undefined : thread.data;
  const pages = data?.pages ?? [];
  // Whoever has the record open has seen what they were told about it, as in Odoo.
  const markRead = useRef(useMarkRead());
  const unread = pages[0]?.unread_up_to;
  useEffect(() => {
    if (unread)
      markRead
        .current(
          {
            up_to: unread,
            model: model.toLowerCase(),
            record_id: String(record.id),
          },
          true,
        )
        .catch(() => {}); // it stays unread, which the bell shows
  }, [unread, model, record.id]);
  const days: { day: string; entries: Entry[] }[] = [];
  for (const entry of pages.flatMap((page) => page.results)) {
    const day = dayOf(entry.created_at);
    if (days.at(-1)?.day !== day) days.push({ day, entries: [] });
    days.at(-1)!.entries.push(entry);
  }
  const started = (now: Draft | null): Draft =>
    now ?? {
      kind: "message",
      open: false,
      body: "",
      files: [],
      people: [],
      intent: createIntent(),
    };
  // Where the focus goes when what had it is gone: the button that opens the box.
  const opener = (kind: PostKind) =>
    top.current?.querySelectorAll("button")[kind === "note" ? 1 : 0];
  const write = (kind: PostKind) => {
    setFocus(true);
    // its own button closes the box again; what was written stays for the next time
    const open = !(draft?.open && draft.kind === kind);
    setDraft({ ...started(draft), kind, open });
  };
  const drop = (event: DragEvent) => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    if (event.type !== "drop") return;
    attach([...event.dataTransfer.files]);
  };
  const attach = (added: File[]) =>
    setDraft((now) => ({
      ...started(now),
      open: true,
      files: [
        ...(now?.files ?? []),
        ...added.map((file) => ({ id: ++files, file })),
      ],
    }));
  return (
    <section
      className={`${views.card} ${styles.chatter}`}
      aria-label="Record history"
      onDragOver={drop}
      onDrop={drop}
    >
      <div className={styles.top} ref={top}>
        <Button
          kind={writing === "note" ? "secondary" : "primary"}
          aria-expanded={writing === "message"}
          onPress={() => write("message")}
        >
          Send message
        </Button>
        <Button
          kind={writing === "note" ? "primary" : "secondary"}
          aria-expanded={writing === "note"}
          onPress={() => write("note")}
        >
          Log note
        </Button>
      </div>
      {draft?.open && (
        <Composer
          path={path}
          draft={draft}
          setDraft={setDraft}
          attach={attach}
          autoFocus={focus}
          sent={() => opener(draft.kind)?.focus()}
        />
      )}
      {(thread.error || failedBefore(thread)) && !data && (
        <ErrorNotice
          error={thread.error}
          asking={failedBefore(thread)}
          retry={() => thread.refetch()}
        >
          Could not load the history.
        </ErrorNotice>
      )}
      {data && !days.length && (
        <p className={views.muted}>Nobody has posted here yet.</p>
      )}
      {days.map(({ day, entries }) => (
        <div key={day} className={styles.day}>
          <h2>{day}</h2>
          {entries.map((entry) => (
            <EntryItem
              key={entry.id}
              entry={entry}
              path={path}
              afterDelete={() => opener("message")}
            />
          ))}
        </div>
      ))}
      {data && thread.hasNextPage && (
        <Button
          loading={thread.isFetchingNextPage}
          onPress={() => void thread.fetchNextPage()}
        >
          Load older
        </Button>
      )}
      {data && thread.isFetchNextPageError && (
        <ErrorNotice error={thread.error} retry={() => thread.fetchNextPage()}>
          Could not load older entries.
        </ErrorNotice>
      )}
    </section>
  );
}
