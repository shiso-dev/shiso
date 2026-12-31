import {
  lazy,
  Suspense,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ComponentProps,
  type ContextType,
  type RefObject,
} from "react";
import {
  keepPreviousData,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  Button,
  ComboBox,
  ComboBoxStateContext,
  Input,
  ListBox,
  ListBoxItem,
} from "react-aria-components";
import { Popover } from "../ui/Popover";
import { Icon } from "./Icon";
import { readJSON } from "../../api/client";
import type { ListPage } from "../../lib/view-types";
import styles from "./Views.module.css";
import { PICKER_CHOICES, PICKER_DEBOUNCE_MS } from "../../lib/limits";
import { recordPath } from "../../api/model-path";
import { choosing, holdWords } from "../../lib/choosing";
import { FieldHelp } from "../ui/FieldHelp";
import { later } from "../../lib/error-routing";

export interface ReferencePickerProps {
  id: string;
  label: string;
  /** What is searched, where the label does not say it ("Value" of a filter on a client). */
  of?: string;
  endpoint: string;
  /** Filters of that list which narrow what is offered. */
  only?: Record<string, string>;
  value: unknown;
  initialLabel?: string;
  required?: boolean;
  disabled?: boolean;
  describedBy?: string;
  invalid?: boolean;
  /** A long name wraps while the field is not typed in, as it does while read. */
  wrap?: boolean;
  onChange: (value: string | number | null) => void;
}
interface Option {
  id: string;
  name: string;
}
/** What a row is called: its `display_name` where the model has one (a person), else `name`. */
export function rowName(row: object) {
  const named = row as { display_name?: unknown; name?: unknown };
  return String(named.display_name ?? named.name ?? "");
}
const ReferenceSearch = lazy(later(() => import("./ReferenceSearch")));
const SEARCH_MORE = "search-more";

/** As in Odoo, a click opens the choices (the library alone opens them only for typing), and
 * while one types the first match is marked, for Enter and Tab to take. */
function PickerInput({
  field,
  mark,
  ...props
}: ComponentProps<typeof Input> & {
  field: RefObject<ContextType<typeof ComboBoxStateContext>>;
  mark?: string;
}) {
  const state = useContext(ComboBoxStateContext);
  useEffect(() => {
    field.current = state;
    if (mark && state?.isOpen && state.selectionManager.focusedKey == null)
      state.selectionManager.setFocusedKey(mark);
  });
  return (
    <Input
      {...props}
      onClick={() => {
        if (state && !state.isOpen) state.open(null, "manual");
      }}
    />
  );
}

export default function ReferencePicker({
  id,
  label,
  of = label,
  endpoint,
  only,
  value,
  initialLabel = "",
  required,
  disabled,
  describedBy,
  invalid,
  wrap,
  onChange,
}: ReferencePickerProps) {
  const [input, setInput] = useState(initialLabel);
  const [search, setSearch] = useState("");
  const [open, setOpen] = useState(false);
  // What the "Search more" dialog starts with; null while it is closed.
  const field = useRef<ContextType<typeof ComboBoxStateContext>>(null);
  const box = useRef<HTMLInputElement>(null);
  // The record that stood there before the box was emptied.
  const emptied = useRef<{ id: unknown; name: string } | null>(null);
  const [more, setMore] = useState<string | null>(null);
  // The window was opened from the field, so the focus goes back there when it has closed, unless
  // the person is elsewhere by then (a window that was waited for is not drawn over writing).
  const opened = useRef(false);
  useEffect(() => {
    if (
      more === null &&
      opened.current &&
      document.activeElement === document.body
    )
      box.current?.focus();
    opened.current = more !== null;
  }, [more]);
  const selectedLabel = useRef(initialLabel);
  // What stands in the box now, for the moment it is left.
  const typedText = useRef(initialLabel);
  const show = (text: string) => {
    typedText.current = text;
    setInput(text);
  };
  // The words were looked up and name no one record: the field says so.
  const [unpicked, setUnpicked] = useState(false);
  const held = useRef<HTMLInputElement | null>(null);
  const hold = (words: boolean) => {
    held.current = box.current ?? held.current;
    holdWords(held.current, words);
  };
  const clear = () => {
    setUnpicked(false);
    hold(false);
  };
  useLayoutEffect(() => () => holdWords(held.current, false), []);
  const searching = useRef(false);
  useEffect(() => {
    const timer = window.setTimeout(
      () => setSearch(input.trim()),
      PICKER_DEBOUNCE_MS,
    );
    return () => window.clearTimeout(timer);
  }, [input]);
  // A deep link such as /projects/new?client=3 carries the id only: name it through the same
  // scoped endpoint the picker searches, so the label is not blank until the user picks again.
  const named = useQuery({
    queryKey: ["reference-name", endpoint, String(value)],
    queryFn: () =>
      readJSON<{ name?: unknown; display_name?: unknown }>(
        recordPath(endpoint, String(value)),
      ),
    enabled:
      value != null && !initialLabel && !selectedLabel.current && !disabled,
    retry: false,
  });
  useEffect(() => {
    const name = named.data && rowName(named.data);
    if (name && !selectedLabel.current) {
      selectedLabel.current = name;
      if (typedText.current) return; // what was typed meanwhile stays
      typedText.current = name;
      setInput(name);
    }
  }, [named.data]);
  // The chosen record's own name is no search: opening the field then offers all records.
  const words = (typed: string) =>
    value != null && typed === selectedLabel.current.trim() ? "" : typed;
  const wanted = words(search);
  const choices = (words: string) => ({
    queryKey: ["reference", endpoint, words, only],
    queryFn: () =>
      readJSON<ListPage>(
        `${endpoint}?${new URLSearchParams({ ...only, ...(words ? { search: words } : {}), ordering: "name", page_size: String(PICKER_CHOICES) })}`,
      ),
  });
  const client = useQueryClient();
  const query = useQuery({
    ...choices(wanted),
    enabled: open && !disabled,
    placeholderData: keepPreviousData,
    retry: false,
  });
  const option = (row: ListPage["results"][number]) => ({
    id: String(row.id),
    name: rowName(row),
  });
  const found = (query.data?.results ?? []).map(option);
  // the results on screen are those of what is in the box
  const settled =
    wanted !== "" &&
    input.trim() === wanted &&
    !query.isPlaceholderData &&
    query.data !== undefined;
  // The chosen record is always among the choices, or the library drops it when the field is left.
  // Typed words that do not match it hide it.
  const unmatched =
    value != null &&
    wanted !== "" &&
    !found.some((row) => row.id === String(value));
  const rows = [
    ...(value == null
      ? []
      : [{ id: String(value), name: selectedLabel.current }]),
    ...found.filter((row) => value == null || row.id !== String(value)),
    ...(query.data && (found.length || wanted)
      ? [{ id: SEARCH_MORE, name: "Search more…" }]
      : []),
  ];
  const choose = (row: Option) => {
    emptied.current = null;
    selectedLabel.current = row.name;
    show(row.name);
    clear();
    // leaving the field reports the chosen record once more: that is no change
    if (row.id !== String(value)) onChange(row.id);
  };
  // Text that was not picked: Enter and Tab take the first match, also when it has not arrived
  // yet; leaving takes a name typed in full or the only match. Else the words stay, the field says
  // so and nothing is saved from it.
  const take = async (first: boolean) => {
    const typed = typedText.current;
    const sought = typed.trim();
    if (!sought) emptied.current = null; // left empty: that was meant
    if (!sought || typed === selectedLabel.current) return clear();
    const page = await client
      .ensureQueryData(choices(sought))
      .catch(() => null);
    // taken by now, or Enter was on "Search more"
    if (typedText.current !== typed || searching.current) return;
    const matches = (page?.results ?? []).map(option);
    const named = matches.filter(
      (row) => row.name.toLocaleLowerCase() === sought.toLocaleLowerCase(),
    );
    const hit = first
      ? matches[0]
      : named.length === 1
        ? named[0]
        : page?.count === 1
          ? matches[0]
          : undefined;
    if (hit) choose(hit);
    else setUnpicked(true);
  };
  // A save waits for the name that is still being looked up.
  const settle = (first: boolean) => {
    const work = take(first).finally(() => choosing.delete(work));
    choosing.add(work);
  };
  return (
    <>
      <ComboBox<Option>
        aria-label={label}
        items={rows}
        disabledKeys={unmatched ? [String(value)] : []}
        inputValue={input}
        selectedKey={value == null ? null : String(value)}
        isRequired={required}
        isDisabled={disabled}
        isInvalid={invalid || unpicked}
        // a record's own name in the box, also one that Escape put back, was not typed: it
        // opens no list
        menuTrigger={input === selectedLabel.current ? "manual" : "input"}
        allowsEmptyCollection
        allowsCustomValue
        defaultFilter={() => true}
        onOpenChange={setOpen}
        onInputChange={(next) => {
          show(next);
          setUnpicked(false);
          hold(next.trim() !== "" && next !== selectedLabel.current);
          // The record stays until another one is taken, also one that the box was just
          // emptied of: only a box that is left empty is saved as empty.
          if (next) {
            const before = value == null ? emptied.current : null;
            if (before) {
              selectedLabel.current = before.name;
              hold(next !== before.name);
              onChange(before.id as string);
            }
            return;
          }
          if (value != null) {
            emptied.current = { id: value, name: selectedLabel.current };
            onChange(null);
          }
          selectedLabel.current = "";
        }}
        onSelectionChange={(key) => {
          if (key === SEARCH_MORE) {
            searching.current = true;
            field.current?.close(); // an open menu hides the dialog from a screen reader
            setMore(words(input.trim()));
            return;
          }
          // the library names the chosen record again whenever it closes the menu
          if (key != null && key === (value == null ? null : String(value)))
            return;
          const row = rows.find((item) => item.id === key);
          if (row) choose(row);
        }}
        onBlur={() => {
          if (!searching.current) settle(false);
        }}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === "Tab") settle(true);
          // Escape puts the old name back
          if (
            event.key === "Escape" &&
            typedText.current !== selectedLabel.current
          ) {
            event.stopPropagation(); // the form does not close on this one
            show(selectedLabel.current);
            clear();
          }
        }}
      >
        <span data-picker data-words={wrap ? input : undefined}>
          <PickerInput
            field={field}
            ref={box}
            mark={settled ? found[0]?.id : undefined}
            id={id}
            aria-describedby={
              [describedBy, unpicked && `${id}-unchosen`]
                .filter(Boolean)
                .join(" ") || undefined
            }
            aria-invalid={invalid || unpicked || undefined}
            autoComplete="off"
          />
          <Icon name="caret" />
        </span>
        <Popover className={styles.popover} data-over-panel>
          {settled && !found.length && (
            <p className={`${styles.menuItem} ${styles.muted}`}>
              No {of.toLowerCase()} matches {wanted}
            </p>
          )}
          <ListBox<Option>
            aria-label={`${label} results`}
            className={styles.timeline}
            renderEmptyState={() => (
              <span className={styles.muted}>
                {query.isError
                  ? "Could not load choices."
                  : query.isFetching
                    ? "" // the shell's badge says it (0175)
                    : "No records"}
              </span>
            )}
          >
            {(row) => (
              <ListBoxItem
                id={row.id}
                textValue={row.name}
                // Only a moved mouse marks a row: the list can open under one that rests.
                onHoverStart={() =>
                  field.current?.selectionManager.setFocusedKey(
                    settled ? (found[0]?.id ?? null) : null,
                  )
                }
                onPointerMove={() =>
                  field.current?.selectionManager.setFocusedKey(row.id)
                }
                className={
                  row.id === SEARCH_MORE
                    ? `${styles.menuItem} ${styles.menuMore}`
                    : unmatched && row.id === String(value)
                      ? styles.sr
                      : styles.menuItem
                }
              >
                {row.name}
              </ListBoxItem>
            )}
          </ListBox>
          {query.isError && (
            <Button
              className={styles.button}
              onPress={() => void query.refetch()}
            >
              Try again
            </Button>
          )}
          <p role="status" className={styles.sr}>
            {query.isError
              ? "Could not load choices. Try again."
              : query.data && !query.isFetching
                ? `${query.data.count} matching ${of.toLowerCase()} choices.`
                : ""}
          </p>
        </Popover>
      </ComboBox>
      {unpicked && (
        <FieldHelp tone="error" id={`${id}-unchosen`}>
          Choose one from the list.
        </FieldHelp>
      )}
      {more !== null && (
        <Suspense fallback={null}>
          <ReferenceSearch
            label={of}
            endpoint={endpoint}
            only={only}
            words={more}
            close={() => {
              searching.current = false;
              show(selectedLabel.current);
              clear();
              setMore(null);
            }}
            choose={(row) => {
              searching.current = false;
              choose(row);
              setMore(null);
            }}
          />
        </Suspense>
      )}
    </>
  );
}
