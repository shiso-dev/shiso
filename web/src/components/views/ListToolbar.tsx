import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { Button, DialogTrigger } from "react-aria-components";
import type { ListPage, ViewNode } from "../../lib/view-types";
import { FieldHelp } from "../ui/FieldHelp";
import { facetLabels, removeLeaf } from "./domain-facets";
import { Icon } from "./Icon";
import { ListPager } from "./ListPager";
import styles from "./Views.module.css";
import { useShortcut } from "../../lib/shortcuts";
import { useServices } from "../../lib/services";
import { arrivedByReturn } from "../../lib/navigation";
import { createPortal } from "react-dom";
import { useRecordFrameHost } from "../PageFrame";

const SearchPanel = lazy(() => import("./SearchPanel"));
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
  const [search, setSearch] = useState(params.get("search") ?? "");
  // A list without filters, groupings or favourites (Attention) has a panel only for a typed term.
  const options =
    filters.length > 0 ||
    groups.length > 0 ||
    Boolean(node?.filter_options?.length) ||
    Boolean(model && node && applySaved);
  const open = asked && (options || Boolean(search));
  const input = useRef<HTMLInputElement>(null);
  const searchBox = useRef<HTMLDivElement>(null);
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
        requestAnimationFrame(() => input.current?.focus()),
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
  // Any change of the address puts its own search back in the field.
  const address = params.toString();
  useEffect(
    () => setSearch(new URLSearchParams(address).get("search") ?? ""),
    [address],
  );
  const active = (params.get("filter") ?? "").split(",").filter(Boolean);
  const facets = [
    ...active.map((key) => ({
      key: `filter:${key}`,
      label: filters.find((filter) => filter.key === key)?.label ?? key,
      icon: "filter",
      remove: () =>
        change({
          filter: active.filter((item) => item !== key).join(",") || undefined,
          favorite: undefined,
        }),
    })),
    ...(params.has("domain")
      ? facetLabels(params.get("domain")!, node?.filter_options).map(
          (label, index) => ({
            key: `domain:${index}`,
            label,
            icon: "filter",
            remove: () =>
              change({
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
              change({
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
            remove: () => change({ favorite: undefined }),
          },
        ]
      : []),
  ];
  function commit(field?: string) {
    change({
      search: search || undefined,
      search_field: field || undefined,
      favorite: undefined,
    });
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
          {facets.map((facet) => (
            <span className={styles.filterChip} key={facet.key}>
              <Icon name={facet.icon} />
              {facet.label}
              <button
                type="button"
                aria-label={`Remove ${facet.key.startsWith("filter:") ? "filter: " : ""}${facet.label}`}
                onClick={facet.remove}
              >
                <Icon name="cross" />
              </button>
            </span>
          ))}
          <label className={styles.sr} htmlFor="list-search">
            Search this list
          </label>
          <input
            id="list-search"
            ref={input}
            type="search"
            role="combobox"
            placeholder={`Search ${label.toLowerCase()}`}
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
                  (searchError && params.get("search_field")) || undefined,
                );
              }
              if (event.key === "ArrowDown") {
                event.preventDefault();
                setTyping(false);
                setOpen(true);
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
              filters={filters}
              groups={groups}
              params={params}
              node={node}
              model={model}
              search={search}
              autoFocus={!typing}
              close={() => setOpen(false)}
              dismiss={() => setOpen(false)}
              searchFor={commit}
              change={(values) => change({ favorite: undefined, ...values })}
              applySaved={applySaved}
            />
          </Suspense>
        )}
      </DialogTrigger>
      <ListPager
        grouped={params.has("group_by")}
        page={params.get("group_by") ? undefined : page}
        hint={
          params.get("group_by")
            ? groupCount === undefined
              ? "Loading groups"
              : `${groupCount} ${(node?.label ?? label).toLowerCase()}`
            : undefined
        }
        start={start}
        size={Number(params.get("page_size") ?? startData.page_size)}
        step={step}
        resize={(page_size) => change({ page_size })}
      />
      {viewChoice}
      {searchError && (
        <FieldHelp tone="error" id="list-search-error" role="alert">
          {searchError}
        </FieldHelp>
      )}
    </div>
  );
  // The search, pager and view switch sit in the control panel's second row, on the page.
  return host ? createPortal(bar, host) : bar;
}
