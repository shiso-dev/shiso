import { useEffect, useRef, useState } from "react";
import { writeJSON } from "../../api/client";
import { Button } from "../../components/ui/Button";
import ConfirmDialog from "../../components/views/ConfirmDialog";
import { Time } from "../../components/views/Fields";
import { Icon } from "../../components/views/Icon";
import views from "../../components/views/Views.module.css";
import { announce } from "../../components/Toasts";
import { actionWords } from "../../lib/action-words";
import { reportError } from "../../lib/error-routing";
import { useServices } from "../../lib/services";
import { fileSize } from "../../lib/units";
import {
  EMPTY_POST,
  linked,
  useDraft,
  useKeptPlace,
  useSendKey,
  useThreadChanged,
  type Attached,
  type Entry,
} from "./thread";
import { SendHint } from "./Composer";
import styles from "./Chatter.module.css";

const file = (id: number, how: "download" | "preview") =>
  `/api/v1/mail/attachments/${id}/${how}`;

function Files({ files }: { files: readonly Attached[] }) {
  return (
    <ul className={styles.files}>
      {files.map((item) => (
        <li key={item.id}>
          {/* Only what the server calls an image is ever drawn; an SVG is not. */}
          {item.previewable && (
            <a
              href={file(item.id, "preview")}
              target="_blank"
              rel="noopener noreferrer"
            >
              <img
                src={file(item.id, "preview")}
                alt={item.name}
                loading="lazy"
              />
            </a>
          )}
          <span className={styles.row}>
            <a
              href={file(item.id, "download")}
              download
              className={styles.file}
            >
              <Icon name="download" />
              <span>{item.name}</span>
            </a>
            <span className={views.muted}>{fileSize(item.size)}</span>
          </span>
        </li>
      ))}
    </ul>
  );
}

function Changes({ entry }: { entry: Entry }) {
  if (entry.created) return <p>Created</p>;
  // A line in the server's words, such as access given: it changed no field of the record.
  if (entry.body) return <p className={styles.body}>{entry.body}</p>;
  // Every changed field is one this person may not see.
  if (!entry.changes.length)
    return <p className={views.muted}>A change you cannot see.</p>;
  return (
    <ul className={styles.changes}>
      {entry.changes.map((change) => (
        <li key={change.label}>
          <span className={views.muted}>{change.label}:</span>{" "}
          {change.old || change.new ? (
            <>
              {change.old || "None"} → <strong>{change.new || "None"}</strong>
            </>
          ) : (
            "changed" // a long text is recorded without its values
          )}
        </li>
      ))}
    </ul>
  );
}

function EditBox({
  entry,
  text,
  setText,
  path,
  autoFocus,
}: {
  entry: Entry;
  text: string;
  setText: (text: string | null) => void;
  path: string;
  autoFocus: boolean;
}) {
  const { startData } = useServices();
  const changed = useThreadChanged(path);
  const [pending, setPending] = useState(false);
  const box = useRef<HTMLTextAreaElement>(null);
  const empty = !text.trim() && !entry.attachments.length;
  useKeptPlace(`entry/${entry.id}`, box);
  useSendKey(box, () => void save());
  async function save() {
    if (empty || pending) return;
    setPending(true);
    try {
      await writeJSON(
        `/api/v1/mail/messages/${entry.id}/`,
        "PATCH",
        startData.csrf_token,
        { body: text },
      );
      await changed();
      setText(null);
      announce("Changes saved.");
    } catch (error) {
      reportError(error);
    } finally {
      setPending(false);
    }
  }
  return (
    <div className={styles.composer} data-kind={entry.kind}>
      <textarea
        ref={box}
        aria-label={`Text of the ${entry.kind}`}
        value={text}
        rows={3}
        autoFocus={autoFocus}
        onChange={(event) => setText(event.currentTarget.value)}
      />
      {empty && <p className={styles.problem}>{EMPTY_POST}</p>}
      <div className={styles.row}>
        <Button
          kind="primary"
          shortcut="send"
          loading={pending}
          isDisabled={empty}
          onPress={() => void save()}
        >
          Save
        </Button>
        <SendHint />
        <Button isDisabled={pending} onPress={() => setText(null)}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

/** One entry of the chatter: who, when, and what they wrote or changed. */
export function EntryItem({
  entry,
  path,
  afterDelete,
}: {
  entry: Entry;
  path: string;
  /** What gets the focus when this entry, and its buttons with it, is gone. */
  afterDelete: () => HTMLElement | null | undefined;
}) {
  const { startData } = useServices();
  const changed = useThreadChanged(path);
  const [text, setText] = useDraft<string>(
    `entry/${entry.id}`,
    (now) => now !== entry.body,
  );
  const [deleting, setDeleting] = useState(false);
  const { kind } = entry;
  const item = useRef<HTMLElement>(null);
  const gone = useRef(false);
  const edited = useRef(false);
  // The box takes the focus when its button opens it, not when it is drawn anew.
  const [opened, setOpened] = useState(false);
  const edit = (next: string | null) => {
    setText(next);
    edited.current = next === null;
  };
  // The box has closed: the focus goes back to the button that opened it, which is drawn again.
  useEffect(() => {
    if (text !== null || !edited.current) return;
    edited.current = false;
    item.current?.querySelector("button")?.focus();
  }, [text]);
  return (
    <article
      ref={item}
      className={styles.entry}
      data-kind={kind}
      aria-label={`${kind === "tracking" ? "Change" : kind === "note" ? "Note" : "Message"} by ${entry.author?.name ?? "System"}`}
    >
      <header className={styles.row}>
        <strong>{entry.author?.name ?? "System"}</strong>
        <span className={views.muted}>
          <Time value={entry.created_at} />
          {kind === "note" && " · Note"}
          {entry.edited_at && " · edited"}
        </span>
        <span className={styles.tools}>
          {entry.can_edit && text === null && (
            <Button
              iconOnly
              kind="ghost"
              icon="pencil"
              onPress={() => {
                setOpened(true);
                setText(entry.body);
              }}
            >
              {`Edit ${kind}`}
            </Button>
          )}
          {entry.can_delete && (
            <Button
              iconOnly
              kind="ghost"
              icon="trash-2"
              onPress={() => setDeleting(true)}
            >
              {`Delete ${kind}`}
            </Button>
          )}
        </span>
      </header>
      {kind === "tracking" ? (
        <Changes entry={entry} />
      ) : text !== null ? (
        <EditBox
          entry={entry}
          text={text}
          setText={edit}
          path={path}
          autoFocus={opened}
        />
      ) : (
        entry.body && (
          <p className={styles.body}>
            {linked(entry.body).map((piece, index) =>
              piece.href ? (
                <a
                  key={index}
                  href={piece.href}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  {piece.text}
                </a>
              ) : (
                piece.text
              ),
            )}
          </p>
        )
      )}
      {entry.attachments.length > 0 && <Files files={entry.attachments} />}
      {deleting && (
        <ConfirmDialog
          label="Delete"
          words={actionWords("delete", "Delete", `this ${kind}`)}
          sentence={
            entry.attachments.length
              ? "Its text and files are deleted for good."
              : "Its text is deleted for good."
          }
          destructive
          confirm={async () => {
            await writeJSON(
              `/api/v1/mail/messages/${entry.id}/`,
              "DELETE",
              startData.csrf_token,
            );
            gone.current = true;
            await changed();
            announce(`The ${kind} was deleted.`);
          }}
          restoreFocus={({ defaultTarget }) =>
            (gone.current && afterDelete()) || defaultTarget
          }
          close={() => setDeleting(false)}
        />
      )}
    </article>
  );
}
