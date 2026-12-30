import {
  lazy,
  Suspense,
  useEffect,
  useEffectEvent,
  useRef,
  useState,
} from "react";
import { Button, DialogTrigger } from "react-aria-components";
import { useQueries, useQuery } from "@tanstack/react-query";
import type { ListPage, ViewNode } from "../../lib/view-types";
import { recordQuery } from "../../lib/view-data";
import { text } from "./Fields";
import { FieldHelp } from "../ui/FieldHelp";
import {
  facetLabels,
  readTerms,
  recordLeaves,
  removeLeaf,
  writeTerms,
  type Term,
} from "./domain-facets";
import { Icon } from "./Icon";
import { ListPager } from "./ListPager";
import styles from "./Views.module.css";
import { useShortcut } from "../../lib/shortcuts";
import { useServices } from "../../lib/services";
import { arrivedByReturn } from "../../lib/navigation";
import { createPortal } from "react-dom";
import { useRecordFrameHost } from "../PageFrame";
import { later } from "../../lib/error-routing";

const SearchPanel = lazy(later(() => import("./SearchPanel")));
type AddressFilter = NonNullable<ViewNode["address_filters"]>[number];
interface Facet {
  key: string;
  label: string;
  icon: string;
  remove: () => void;
  /** The custom filter's condition on a link: its index there. */
  leaf?: number;
  /** The record that the address narrows the list to: its name follows the label. */
  record?: { of: AddressFilter; id: string };
}
function FacetChip({ facet }: { facet: Facet }) {
  return (
    <span className={styles.filterChip}>
      <Icon name={facet.icon} />
      <span title={facet.label}>{facet.label}</span>
      <button
        type="button"
        aria-label={`Remove ${facet.key.startsWith("filter:") ? "filter: " : ""}${facet.label}`}
        onClick={facet.remove}
      >
        <Icon name="cross" />
      </button>
    </span>
  );
}
function RecordChip({ facet }: { facet: Facet }) {
  const { of, id } = facet.record!;
  const record = useQuery({ ...recordQuery(of.endpoint, id), retry: false });
  if (record.isPending) return null;
  // a record this person may not read is not named
  const name = text(record.data?.[of.title]);
  return (
    <FacetChip
      facet={{
        ...facet,
        label: name ? `${facet.label}: ${name}` : facet.label,
      }}
    />
  );
}
/** A condition of the custom filter on a link: the records are named, not numbered. */
function LeafChip({
  facet,
  domain,
  index,
  fields,
}: {
  facet: Facet;
  domain: string;
  index: number;
  fields: NonNullable<ViewNode["filter_options"]>;
}) {
  const { key, endpoint, ids } = recordLeaves(domain, fields)[index]!;
  const records = useQueries({
    queries: ids.map((id) => ({
      ...recordQuery(endpoint!, id),
      retry: false,
    })),
  });
  if (records.some((record) => record.isPending)) return null;
  // a record this person may not read keeps its number
  const choices = ids.map((id, at) => ({
    value: id,
    label: text(records[at]!.data?.name) || id,
  }));
  const named = fields.map((field) =>
    field.key === key ? { ...field, choices } : field,
  );
  return (
    <FacetChip
      facet={{ ...facet, label: facetLabels(domain, named)[index]! }}
    />
  );
}
interface Props {
  viewChoice?: React.ReactNode;
  /** Facets the list applies by itself: shown, not removable. */
  defaults?: string[];
  /** Why the server refused the search text, shown under the search field. */
  searchError?: string;
  label: string;
  filters: ViewNode[];
  params: URLSearchParams;
  page?: ListPage;
  start: number;
  change: (values: Record<string, string | undefined>) => void;
  step: (link: string, start: number) => void;
  groups?: NonNullable<ViewNode["group_by"]>;
  groupCount?: number;
  model?: string;
  node?: ViewNode;
  applySaved?: (
    values: Record<string, string | undefined>,
    notice: string,
  ) => void;
}
export function ListToolbar({
  label,
  filters,
  params,
  page,
  start,
  change,
  step,
  groups = [],
  groupCount,
  model,
  node,
  applySaved,
  viewChoice,
  defaults = [],
  searchError,
}: Props) {
  const { startData } = useServices();
  const host = useRecordFrameHost("bar");
  const [asked, setOpen] = useState(false);
  const [typing, setTyping] = useState(false);
  // Every search is a tag. A list with a kind of search of its own that stays in the box (the
  // logs' regular expression) has no tags: its box holds the one search.
  const boxed = node?.search_options?.some((option) => option.in_box);
  const fieldOf = (key: string) =>
    node?.search_options?.find((field) => field.key === key && !field.in_box);
  const isTag = ([field]: Term) => (field ? Boolean(fieldOf(field)) : !boxed);
  const terms = readTerms(params);
  const typed = terms.find((term) => !isTag(term))?.[1] ?? "";
  const [search, setSearch] = useState(typed);
  // The searches sent to the address and not yet shown by it: the screen shows the address before
  // them while it loads (0175), so their tags and the next search build on these.
  const [sent, setSent] = useState<Term[] | null>(null);
  const standing = sent ?? terms;
  const tags = standing.filter(isTag);
  // A list without filters, groupings or favourites (Attention) has a panel only for a typed term.
  const options =
    filters.length > 0 ||
    groups.length > 0 ||
    Boolean(node?.filter_options?.length) ||
    Boolean(model && node && applySaved);
  const open = asked && (options || Boolean(search));
  const input = useRef<HTMLInputElement>(null);
  const searchBox = useRef<HTMLDivElement>(null);
  const [layer, setLayer] = useState<HTMLDivElement | null>(null);
  const wasOpen = useRef(false);
  useEffect(() => {
    if (arrivedByReturn(window.history.state?.navigationKind))
      input.current?.focus({ preventScroll: true });
    // when the page first shows, and again if the bar moves into the control panel's row
  }, [host]);
  // The one focus return for every way the panel closes: a second, earlier one would fire after
  // the person (or a test) has already moved focus on.
  useEffect(() => {
    const returnFocus = wasOpen.current && !open;
    wasOpen.current = open;
    if (returnFocus)
      requestAnimationFrame(() =>
        requestAnimationFrame(() => {
          // not from a person who went elsewhere (Ctrl K, the top bar's search, another button)
          const at = document.activeElement;
          if (at === document.body || searchBox.current?.contains(at))
            input.current?.focus({ preventScroll: true });
        }),
      );
  }, [open]);
  useShortcut(
    "closeSearch",
    (event) => {
      if (!event.defaultPrevented) {
        event.preventDefault();
        setOpen(false);
      }
    },
    open,
  );
  const sendTerms = (next: Term[]) => {
    setSent(next);
    change({ ...writeTerms(next), favorite: undefined });
  };
  // Every other change takes the searches still on their way along.
  const changeKeeping: Props["change"] = (values) =>
    change({ ...(sent && writeTerms(sent)), ...values });
  // Back or Forward gives them up, also where the address on screen stays the same.
  useEffect(() => {
    const giveUp = () => setSent(null);
    window.addEventListener("popstate", giveUp);
    return () => window.removeEventListener("popstate", giveUp);
  }, []);
  // Any change of the address puts its own search back in the field, except our own arriving:
  // what was typed meanwhile stays.
  const address = params.toString();
  const shown = params.get("search") ?? "";
  const arrived = useEffectEvent(() => {
    const own = sent && (writeTerms(sent).search ?? "") === shown;
    setSent(null);
    if (!own) setSearch(typed);
  });
  useEffect(() => arrived(), [address]);
  const active = (params.get("filter") ?? "").split(",").filter(Boolean);
  // What a link narrowed the list to stands first, so Backspace takes the person's own filters first.
  const linked: Facet[] = node?.address_filters
    ? [...params].flatMap(([key, value]) => {
        const of = node.address_filters!.find((item) => item.key === key);
        const own = node.filter_options?.some((option) => option.key === key);
        if (!of && !own) return [];
        return {
          key: `filter:${key}=`,
          label:
            of?.label ??
            facetLabels(
              JSON.stringify([[key, "=", value]]),
              node.filter_options,
            )[0],
          icon: "filter",
          remove: () =>
            changeKeeping({ [key]: undefined, favorite: undefined }),
          record: of && { of, id: value },
        };
      })
    : [];
  const facets: Facet[] = [
    ...linked,
    ...tags.map(([field, text], index) => ({
      key: `filter:term${index}`,
      label: `${fieldOf(field)?.label ?? "All fields"}: ${text}`,
      icon: "filter",
      remove: () =>
        sendTerms(
          standing.filter(([at, value]) => at !== field || value !== text),
        ),
    })),
    ...active.map((key) => ({
      key: `filter:${key}`,
      label: filters.find((filter) => filter.key === key)?.label ?? key,
      icon: "filter",
      remove: () =>
        changeKeeping({
          filter: active.filter((item) => item !== key).join(",") || undefined,
          favorite: undefined,
        }),
    })),
    ...(params.has("domain")
      ? facetLabels(params.get("domain")!, node?.filter_options).map(
          (label, index) => ({
            key: `domain:${index}`,
            label,
            leaf: recordLeaves(params.get("domain")!, node?.filter_options)[
              index
            ]?.ids.length
              ? index
              : undefined,
            icon: "filter",
            remove: () =>
              changeKeeping({
                domain: removeLeaf(params.get("domain")!, index),
                favorite: undefined,
              }),
          }),
        )
      : []),
    ...(params.has("group_by")
      ? [
          {
            key: "group",
            label:
              groups.find(
                (group) => group.key === params.get("group_by")?.split(":")[0],
              )?.label ?? "Group",
            icon: "group",
            remove: () =>
              changeKeeping({
                group_by: undefined,
                expanded: undefined,
                favorite: undefined,
              }),
          },
        ]
      : []),
    ...(params.has("favorite")
      ? [
          {
            key: "favorite",
            label: params.get("favorite")!,
            icon: "star",
            remove: () => changeKeeping({ favorite: undefined }),
          },
        ]
      : []),
  ];
  // The panel saves and marks what the tags show, also before the address does.
  const standingParams = new URLSearchParams(params);
  for (const [key, value] of Object.entries(sent ? writeTerms(sent) : {}))
    if (value) standingParams.set(key, value);
    else standingParams.delete(key);
  function commit(field = "") {
    const added: Term[] = search.trim() ? [[field, search]] : [];
    const kept = tags.filter(
      ([at, text]) => at !== field || text !== added[0]?.[1],
    );
    sendTerms([...kept, ...added]);
    if (!boxed) setSearch("");
    setOpen(false);
    input.current?.focus();
  }
  const bar = (
    <div
      className={styles.toolbar}
      role="region"
      aria-label="List search and pages"
    >
      <DialogTrigger isOpen={open} onOpenChange={setOpen}>
        <div className={styles.searchBox} ref={searchBox}>
          <Icon name="search" />
          {defaults.map((label) => (
            <span className={styles.filterChip} key={`default:${label}`}>
              <Icon name="filter" />
              {label}
            </span>
          ))}
          {facets.map((facet) =>
            facet.leaf !== undefined ? (
              <LeafChip
                key={facet.key}
                facet={facet}
                domain={params.get("domain")!}
                index={facet.leaf}
                fields={node!.filter_options!}
              />
            ) : facet.record ? (
              <RecordChip key={facet.key} facet={facet} />
            ) : (
              <FacetChip key={facet.key} facet={facet} />
            ),
          )}
          <label className={styles.sr} htmlFor="list-search">
            Search this list
          </label>
          <input
            id="list-search"
            ref={input}
            type="search"
            role="combobox"
            placeholder="Search…"
            value={search}
            aria-expanded={open}
            aria-controls={open ? "list-search-panel" : undefined}
            aria-haspopup="dialog"
            aria-invalid={Boolean(searchError) || undefined}
            aria-describedby={searchError ? "list-search-error" : undefined}
            onClick={() => {
              setTyping(true);
              setOpen(true);
            }}
            onChange={(event) => {
              setTyping(true);
              setSearch(event.target.value);
              setOpen(Boolean(event.target.value));
            }}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                // correcting a refused search keeps its kind (a regular expression)
                commit(
                  boxed && searchError
                    ? (params.get("search_field") ?? "")
                    : "",
                );
              }
              if (event.key === "ArrowDown") {
                event.preventDefault();
                setTyping(false);
                setOpen(true);
                // already open: nothing else would move the focus into it
                document
                  .querySelector<HTMLElement>("#list-search-panel button")
                  ?.focus({ preventScroll: true });
              }
              if (event.key === "Escape") {
                setOpen(false);
              }
              if (event.key === "Backspace" && !search) facets.at(-1)?.remove();
            }}
          />
          <Button
            className={styles.iconButton}
            // hidden, not left out: the DialogTrigger needs its button
            style={options ? undefined : { visibility: "hidden" }}
            aria-label="Search options"
            aria-controls={open ? "list-search-panel" : undefined}
            onPress={() => setTyping(false)}
          >
            <Icon name="caret" />
          </Button>
        </div>
        {open && (
          <Suspense fallback={null}>
            <SearchPanel
              triggerRef={searchBox}
              container={layer}
              filters={filters}
              groups={groups}
              params={standingParams}
              node={node}
              model={model}
              search={search}
              autoFocus={!typing}
              close={() => setOpen(false)}
              dismiss={() => setOpen(false)}
              searchFor={commit}
              change={(values) =>
                changeKeeping({ favorite: undefined, ...values })
              }
              applySaved={applySaved}
            />
          </Suspense>
        )}
      </DialogTrigger>
      <div className={styles.barEnd}>
        <ListPager
          grouped={params.has("group_by")}
          page={params.get("group_by") ? undefined : page}
          hint={
            params.get("group_by")
              ? groupCount === undefined
                ? undefined
                : `${groupCount} ${(node?.label ?? label).toLowerCase()}`
              : undefined
          }
          start={start}
          size={Number(params.get("page_size") ?? startData.page_size)}
          step={step}
          resize={(page_size) => changeKeeping({ page_size })}
        />
        {viewChoice}
      </div>
      {searchError && (
        <FieldHelp tone="error" id="list-search-error" role="alert">
          {searchError}
        </FieldHelp>
      )}
    </div>
  );
  // The search, pager and view switch sit in the page's top row, after the title.
  if (!host) return bar;
  return createPortal(
    <>
      {bar}
      <div ref={setLayer} className={styles.panelLayer} />
    </>,
    host,
  );
}
