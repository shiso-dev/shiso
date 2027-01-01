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
  fieldName,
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
import { createPortal, flushSync } from "react-dom";
import { useRecordFrameHost } from "../PageFrame";
import { later } from "../../lib/error-routing";
import { notify } from "../Toasts";
import {
  filterTags,
  holdsOf,
  leftOfFavourite,
  toggledFilters,
  tornApart,
  withoutUnknownSearches,
  type Values,
} from "./search-holds";

const SearchPanel = lazy(later(() => import("./SearchPanel")));
type AddressFilter = NonNullable<ViewNode["address_filters"]>[number];
interface Facet {
  key: string;
  label: string;
  icon: string;
  remove: () => void;
  /** What it stands for in the address, as a favourite names it (`leftOfFavourite`). */
  part?: string;
  /** The custom filter's condition on a link: its index there. */
  leaf?: number;
  /** The record that the address narrows the list to: its name follows the label. */
  record?: { of: AddressFilter; id: string };
  /** The tooltip, where the label needs saying more; else the label. */
  help?: string;
}
function FacetChip({ facet }: { facet: Facet }) {
  return (
    <span className={styles.filterChip}>
      <Icon name={facet.icon} />
      <span title={facet.help ?? facet.label}>{facet.label}</span>
      <button
        type="button"
        data-cross=""
        aria-label={`Remove ${facet.key.startsWith("filter:") ? "filter: " : ""}${facet.label}`}
        onClick={(event) => {
          // by the keyboard (no click count), the focus stays in the box: on the next cross,
          // else the one before, else the field
          if (event.detail) return facet.remove();
          const box = event.currentTarget.closest("[data-search-box]")!;
          const crosses = () =>
            box.querySelectorAll<HTMLElement>("[data-cross]");
          const at = [...crosses()].indexOf(event.currentTarget);
          flushSync(facet.remove);
          const left = crosses();
          (left[at] ?? left[at - 1] ?? box.querySelector("input"))?.focus();
        }}
      >
        <Icon name="cross" />
      </button>
    </span>
  );
}
function RecordChip({ facet }: { facet: Facet }) {
  const { of, id } = facet.record!;
  const record = useQuery({ ...recordQuery(of.endpoint!, id), retry: false });
  if (record.isPending) return null;
  // a record this person may not read is not named
  const name = text(record.data?.[of.title!]);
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
  change: (values: Values, replace?: boolean) => void;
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
    node?.search_options?.find(
      (field) => field.key === fieldName(key) && !field.in_box,
    );
  const isTag = ([key]: Term) =>
    fieldName(key) ? Boolean(fieldOf(key)) : !boxed;
  const typed = readTerms(params).find((term) => !isTag(term))?.[1] ?? "";
  const [search, setSearch] = useState(typed);
  // What was sent to the address and is not yet shown by it: the screen shows the address before
  // it while it loads (0175), so the tags and the next change build on it.
  const [sent, setSent] = useState<Values | null>(null);
  const standingParams = new URLSearchParams(params);
  for (const [key, value] of Object.entries(sent ?? {}))
    if (value) standingParams.set(key, value);
    else standingParams.delete(key);
  const loading = standingParams.toString() !== params.toString();
  const standing = readTerms(standingParams);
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
  const send = (values: Values) => {
    const next = { ...sent, ...values };
    setSent(next);
    change(next);
  };
  const sendTerms = (next: Term[]) => send(writeTerms(next));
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
    const own = sent && (!("search" in sent) || (sent.search ?? "") === shown);
    setSent(null);
    if (!own) setSearch(typed);
  });
  useEffect(() => arrived(), [address]);
  // an address may ask a field this list does not have: it opens without that search
  const known = node?.search_options?.map((option) => option.key);
  const cleaned = known && withoutUnknownSearches(params, known);
  const told = useRef("");
  const leaveOut = useEffectEvent(() => {
    if (!cleaned || told.current === address) return;
    told.current = address;
    change(cleaned.values, true);
    notify(
      `This list cannot be searched by “${cleaned.unknown}”, so that search was left out.`,
      "warning",
    );
  });
  const ready = Boolean(known);
  useEffect(() => leaveOut(), [address, ready]);
  const active = (standingParams.get("filter") ?? "")
    .split(",")
    .filter(Boolean);
  // What a link narrowed the list to stands first, so Backspace takes the person's own filters first.
  const linked: Facet[] = node?.address_filters
    ? [...standingParams].flatMap(([key, value]) => {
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
          remove: () => send({ [key]: undefined }),
          record: of?.endpoint ? { of, id: value } : undefined,
        };
      })
    : [];
  const domain = standingParams.get("domain");
  const grouping = standingParams.get("group_by");
  const facets: Facet[] = [
    ...linked,
    // one tag for each field, its words joined by "or" (as Odoo)
    ...[...new Set(tags.map(([key]) => key))].map((key) => ({
      key: `filter:term:${key}`,
      part: `term:${key}`,
      label: `${fieldOf(key)?.label ?? "All fields"}: ${tags
        .filter(([at]) => at === key)
        .map(([, text]) => text)
        .join(" or ")}`,
      icon: "filter",
      remove: () => sendTerms(standing.filter(([at]) => at !== key)),
    })),
    ...filterTags(active, filters).map(({ keys, label }) => ({
      key: `filter:${keys[0]}`,
      part: `filter:${keys[0]}`,
      label,
      help: filters.find((filter) => filter.key === keys[0])?.help,
      icon: "filter",
      remove: () =>
        send({
          filter:
            active.filter((item) => !keys.includes(item)).join(",") ||
            undefined,
        }),
    })),
    ...(domain
      ? facetLabels(domain, node?.filter_options).map((label, index) => ({
          key: `domain:${index}`,
          part: `domain:${label}`,
          label,
          leaf: recordLeaves(domain, node?.filter_options)[index]?.ids.length
            ? index
            : undefined,
          icon: "filter",
          remove: () => send({ domain: removeLeaf(domain, index) }),
        }))
      : []),
    ...(grouping
      ? [
          {
            key: "group",
            part: "group",
            label:
              groups.find((group) => group.key === grouping.split(":")[0])
                ?.label ?? "Group",
            icon: "group",
            remove: () => send({ group_by: undefined, expanded: undefined }),
          },
        ]
      : []),
  ];
  // An applied favourite is one tag: what it holds stands in it, what came after beside it.
  const favourite = standingParams.get("favorite");
  const left = favourite
    ? leftOfFavourite(standingParams, node?.filter_options)
    : null;
  const rest = tornApart(left, active, filters) ? "broken" : left;
  if (favourite && rest !== "broken") {
    const star: Facet = {
      key: "favorite",
      label: favourite,
      icon: "star",
      remove: () => send(rest?.values ?? { favorite: undefined }),
    };
    // without a note of what it holds (an old address) its parts stand beside it
    if (rest)
      facets.splice(
        0,
        facets.length,
        ...facets.filter((facet) => !facet.part || !rest.held.has(facet.part)),
      );
    facets.splice(linked.length, 0, star);
  }
  function commit(field = "") {
    // what is added to a favourite must match it too, so it takes a key the favourite does not use
    let key = field;
    if (rest && rest !== "broken")
      for (let n = 1; rest.held.has(`term:${key}`); n++) key = `${field}~${n}`;
    const added: Term[] = search.trim() ? [[key, search]] : [];
    const kept = tags.filter(
      ([at, text]) => at !== key || text !== added[0]?.[1],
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
        <div className={styles.searchBox} ref={searchBox} data-search-box="">
          <Icon name="search" />
          <div className={styles.searchTags}>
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
                  domain={domain!}
                  index={facet.leaf}
                  fields={node!.filter_options!}
                />
              ) : facet.record ? (
                <RecordChip key={facet.key} facet={facet} />
              ) : (
                <FacetChip key={facet.key} facet={facet} />
              ),
            )}
          </div>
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
              toggle={(key) =>
                send({
                  filter:
                    toggledFilters(
                      active,
                      filters,
                      key,
                      rest && rest !== "broken" ? rest.held : undefined,
                    ).join(",") || undefined,
                })
              }
              groups={groups}
              params={standingParams}
              node={node}
              model={model}
              search={search}
              autoFocus={!typing}
              close={() => setOpen(false)}
              dismiss={() => setOpen(false)}
              searchFor={commit}
              change={send}
              applySaved={
                applySaved &&
                ((values, notice) => {
                  setSent(null);
                  applySaved(
                    { ...values, favorite_holds: holdsOf(values) },
                    notice,
                  );
                })
              }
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
          // the pages of the rows on screen would drop what is still on its way
          step={(link, at) => {
            if (!loading) step(link, at);
          }}
          resize={(page_size) => send({ page_size })}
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
