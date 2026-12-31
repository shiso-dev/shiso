import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { flushSync } from "react-dom";
import { FileTrigger } from "react-aria-components";
import { useQuery } from "@tanstack/react-query";
import { isNetworkError } from "../../api/connection";
import { readJSON, writeJSON } from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Kbd } from "../../components/ui/Kbd";
import { Popover } from "../../components/ui/Popover";
import views from "../../components/views/Views.module.css";
import { announce } from "../../components/Toasts";
import { reportError } from "../../lib/error-routing";
import type { createIntent } from "../../lib/intent";
import { useServices } from "../../lib/services";
import { fileSize } from "../../lib/units";
import { useListAtField } from "./list-place";
import {
  EMPTY_POST,
  useKeptPlace,
  useSendKey,
  useThreadChanged,
  type Entry,
  type Person,
  type PostKind,
} from "./thread";
import styles from "./Chatter.module.css";
export interface Draft {
  open: boolean;
  kind: PostKind;
  body: string;
  files: { id: number; file: File }[];
  /** The people picked from the list; one counts only while the text still names them. */
  people: Person[];
  /** The key of the post being tried. It lives as long as the draft, not as the box: a post whose
   * answer was lost is sent again with its key, also after the box was closed. */
  intent: ReturnType<typeof createIntent>;
}
const WORDS = {
  message: {
    label: "Message",
    hint: "Everybody who can open this record can read it. Its followers and the people you mention are told.",
    send: "Send",
    done: "Message sent.",
  },
  note: {
    label: "Note",
    hint: "Everybody who can open this record can read it. Only the people you mention are told.",
    send: "Log",
    done: "Note logged.",
  },
};
/** The start of a mention being typed: `@` at a word's start, up to the caret. */
const TYPED = /(?:^|\s)@([^@\n]{0,60})$/;
const named = (body: string, person: Person) =>
  body
    .split(`@${person.name}`)
    .slice(1)
    .some((rest) => !/^[\p{L}\p{N}_]/u.test(rest));
/** The key beside the button, as in Odoo; not on a touch screen, which has none. */
export function SendHint() {
  return (
    <span className={`${views.muted} ${styles.hint}`}>
      or press <Kbd id="send" />
    </span>
  );
}
/** The plain text box of a message or a note, with mentions and files. */
export function Composer({
  path,
  draft,
  setDraft,
  attach,
  autoFocus,
  sent,
}: {
  path: string;
  draft: Draft;
  setDraft: (draft: Draft | null) => void;
  attach: (files: File[]) => void;
  autoFocus: boolean;
  sent: () => void;
}) {
  const { startData } = useServices();
  const changed = useThreadChanged(path);
  const id = useId();
  const box = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  const [refused, setRefused] = useState(false);
  const [typed, setTyped] = useState<string | null>(null);
  const [active, setActive] = useState(0);
  const people = useQuery({
    queryKey: ["chatter-people", path],
    queryFn: () => readJSON<Person[]>(`${path}mentions/`),
    enabled: typed !== null,
    retry: false,
  });
  const wanted = typed?.toLowerCase() ?? "";
  const found =
    typed === null
      ? []
      : (people.data ?? []).filter((person) =>
          `${person.name}\n${person.username}`.toLowerCase().includes(wanted),
        );
  const words = WORDS[draft.kind];
  const [list, setList] = useState<HTMLElement | null>(null);
  useListAtField(box, list);
  // The login name only tells two people of one name apart.
  const label = ({ name, username }: Person) =>
    (people.data ?? []).filter((other) => other.name === name).length > 1
      ? `${name} (${username})`
      : name;
  useKeptPlace(path, box);
  useSendKey(box, () => void send());
  // Not `onSelect`: when Save draws the page again while the file window is open, React no longer
  // hears the input that opened it, and the file would be lost. So this is not taken back either.
  useEffect(() => {
    const input = picker.current!;
    input.onchange = () => {
      setRefused(false);
      attach([...(input.files ?? [])]);
    };
  });
  function follow() {
    const { value, selectionStart } = box.current!;
    setTyped(TYPED.exec(value.slice(0, selectionStart))?.[1] ?? null);
    setActive(0);
  }
  function pick(person: Person) {
    const { value, selectionStart } = box.current!;
    const start = selectionStart - typed!.length;
    const body = `${value.slice(0, start)}${person.name} ${value.slice(selectionStart)}`;
    // Who is no longer in the text goes now: a namesake picked next would bring them back.
    // shortcut: of two namesakes in one text, deleting one name still tells both; keep the
    // place of each mention if that ever matters.
    const kept = draft.people.filter((other) => named(value, other));
    // At once, not a frame later: the next key may already have moved the focus or the cursor.
    flushSync(() => {
      setDraft({ ...draft, body, people: [...kept, person] });
      setTyped(null);
    });
    const caret = start + person.name.length + 1;
    box.current?.focus();
    box.current?.setSelectionRange(caret, caret);
  }
  function onKeyDown(event: KeyboardEvent) {
    if (!found.length) return;
    const step = { ArrowDown: 1, ArrowUp: found.length - 1 }[event.key];
    if (step) setActive((active + step) % found.length);
    else if (event.key === "Enter" || event.key === "Tab") pick(found[active]);
    else if (event.key === "Escape") setTyped(null);
    else return;
    event.preventDefault(); // the key was the list's, not the form's
  }
  async function send() {
    if (busy.current) return;
    if (!draft.body.trim() && !draft.files.length) {
      setRefused(true);
      return;
    }
    const { kind, body, files } = draft;
    const mentions = [
      ...new Set(
        draft.people.filter((p) => named(body, p)).map((person) => person.id),
      ),
    ];
    let content: FormData | object = { kind, body, mentions };
    if (files.length) {
      const form = new FormData();
      form.append("kind", kind);
      form.append("body", body);
      mentions.forEach((person) => form.append("mentions", String(person)));
      files.forEach(({ file }) => form.append("files", file));
      content = form;
    }
    busy.current = true;
    setPending(true);
    try {
      await writeJSON<Entry>(
        `${path}messages/`,
        "POST",
        startData.csrf_token,
        content,
        // a file has no text to compare, so its own number stands for it
        draft.intent.keyFor({
          kind,
          body,
          mentions,
          files: files.map((f) => f.id),
        }),
      );
      await changed();
      setDraft(null);
      const now = document.activeElement;
      // not from a person who has gone on while it was sent
      if (now === document.body || box.current?.parentElement?.contains(now))
        sent();
      announce(words.done);
    } catch (error) {
      // a lost answer is asked for again with the same key; a refusal ends that try
      if (!isNetworkError(error)) draft.intent.clear();
      reportError(error);
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  return (
    <div className={styles.composer} data-kind={draft.kind}>
      <textarea
        ref={box}
        aria-label={words.label}
        aria-describedby={`${id}-hint${refused ? ` ${id}-problem` : ""}`}
        aria-invalid={refused || undefined}
        aria-autocomplete="list"
        aria-controls={found.length ? `${id}-people` : undefined}
        aria-activedescendant={
          found.length ? `${id}-${found[active].id}` : undefined
        }
        value={draft.body}
        rows={3}
        readOnly={pending}
        autoFocus={autoFocus}
        onChange={(event) => {
          setRefused(false);
          setDraft({ ...draft, body: event.currentTarget.value });
          follow();
        }}
        onClick={follow}
        onKeyDown={onKeyDown}
        onBlur={() => setTyped(null)}
      />
      <Popover
        isNonModal
        triggerRef={box}
        ref={setList}
        isOpen={found.length > 0}
        onOpenChange={(open) => {
          if (!open) setTyped(null);
        }}
        placement="bottom start"
        className={`${views.popover} ${styles.names}`}
      >
        <ul
          id={`${id}-people`}
          role="listbox"
          aria-label="People to mention"
          className={styles.people}
          // the text box keeps the focus, also when the list's scrollbar is taken
          onMouseDown={(event) => event.preventDefault()}
        >
          {found.map((person, index) => (
            <li
              key={person.id}
              id={`${id}-${person.id}`}
              role="option"
              aria-selected={index === active}
              className={views.menuItem}
              data-hovered={index === active || undefined}
              ref={(item) => {
                if (index === active)
                  item?.scrollIntoView?.({ block: "nearest" });
              }}
              // not on enter: a list that opens under a resting pointer marks nothing
              onPointerMove={() => setActive(index)}
              onClick={() => pick(person)}
            >
              {label(person)}
            </li>
          ))}
        </ul>
      </Popover>
      <p id={`${id}-hint`} className={views.muted}>
        {words.hint}
      </p>
      {refused && (
        <p id={`${id}-problem`} role="alert" className={styles.problem}>
          {EMPTY_POST}
        </p>
      )}
      {draft.files.length > 0 && (
        <ul className={styles.files}>
          {draft.files.map((item) => (
            <li key={item.id} className={styles.row}>
              <span className={styles.name}>{item.file.name}</span>
              <span className={views.muted}>{fileSize(item.file.size)}</span>
              <Button
                iconOnly
                kind="ghost"
                icon="cross"
                isDisabled={pending}
                onPress={() =>
                  setDraft({
                    ...draft,
                    files: draft.files.filter((other) => other !== item),
                  })
                }
              >
                {`Remove ${item.file.name}`}
              </Button>
            </li>
          ))}
        </ul>
      )}
      <div className={styles.row}>
        <Button
          kind="primary"
          shortcut="send"
          loading={pending}
          onPress={() => void send()}
        >
          {words.send}
        </Button>
        <SendHint />
        <FileTrigger allowsMultiple ref={picker}>
          <Button kind="ghost" icon="paperclip" isDisabled={pending}>
            Attach files
          </Button>
        </FileTrigger>
      </div>
    </div>
  );
}
