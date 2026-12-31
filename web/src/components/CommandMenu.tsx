import { optimistic } from "../lib/optimistic";
import {
  useEffect,
  useState,
  type MutableRefObject,
  type RefObject,
} from "react";
import { useQueries, useQuery } from "@tanstack/react-query";
import { loadViews } from "../lib/view-data";
import { STALE_SLOW_MS } from "../lib/limits";
import { creators } from "./views/creators";
import { canCreate } from "../lib/can-create";
import {
  createCommands,
  matchPages,
  navigationCommands,
  usePageCommandList,
  type Command,
} from "../lib/commands";
import { Kbd } from "./ui/Kbd";
import { notifyUndo } from "../lib/notifications";
import { openShortcutSheet } from "./ShortcutSheet";
import { usePrefetch } from "../lib/prefetch";
import { Popover } from "./ui/Popover";
import { useServices } from "../lib/services";
import { useOpenAction } from "../lib/open-action";
import { entriesQuery, type NavigationEntry } from "../lib/interface-state";
import { Button } from "./ui/Button";
import styles from "./Shell.module.css";
import { GLOBAL_SEARCH_DEBOUNCE_MS } from "../lib/limits";
import { SETTINGS_GROUP } from "../lib/navigation";

interface Hit {
  kind: string;
  id: number | string;
  label: string;
  context: string;
  route: string;
}
/** One line of the menu: a search hit, a pinned or recent item, or a command. */
export type Row = Hit & {
  group: string;
  run?: () => void;
  shortcut?: Command["shortcut"];
};
/** What the search field needs from the menu for Arrow, Home, End and Enter. */
export interface Menu {
  rows: Row[];
  choose: (row: Row) => void;
}
interface Props {
  open: boolean;
  setOpen: (open: boolean) => void;
  query: string;
  setQuery: (query: string) => void;
  selected: number;
  setSelected: (selected: number) => void;
  input: RefObject<HTMLInputElement | null>;
  box: RefObject<HTMLDivElement | null>;
  popover: RefObject<HTMLDivElement | null>;
  menu: MutableRefObject<Menu>;
  setCount: (count: number) => void;
}
/** The open menu, loaded on intent so it stays out of the first screen. */
export default function CommandMenu({
  open,
  setOpen,
  query,
  setQuery,
  selected,
  setSelected,
  input,
  box,
  popover,
  menu,
  setCount,
}: Props) {
  const services = useServices();
  const openAction = useOpenAction();
  const [committed, setCommitted] = useState("");
  useEffect(() => {
    const timer = window.setTimeout(
      () => setCommitted(query.trim()),
      GLOBAL_SEARCH_DEBOUNCE_MS,
    );
    return () => window.clearTimeout(timer);
  }, [query]);
  const prefetch = usePrefetch();
  const entries = useQuery({ ...entriesQuery, enabled: open });
  const hits = useQuery({
    queryKey: ["global-search", committed],
    queryFn: () =>
      services.data.read<{ results: Hit[] }>(
        `/api/v1/search?q=${encodeURIComponent(committed)}`,
      ),
    enabled: open && committed.length >= 2 && committed === query.trim(),
  });
  const pins = entries.data?.results ?? [];
  const pageCommands = usePageCommandList();
  const models = useQueries({
    queries: [
      ...new Set(
        // Settings entries are pages with their own screens (no model views to ask for).
        services.navigation.apps
          .filter((app) => app.key !== SETTINGS_GROUP)
          .flatMap((app) => app.items)
          .flatMap((item) =>
            item.action.type === "window" && item.action.model
              ? [item.action.model]
              : [],
          ),
      ),
    ].map((model) => ({
      queryKey: ["views", model],
      queryFn: () => loadViews(model, services.viewCache),
      staleTime: STALE_SLOW_MS,
      retry: false,
      enabled: open,
    })),
  });
  const text = query.trim().toLowerCase();
  const named = (command: Command) =>
    command.label.toLowerCase().includes(text);
  const actions: Command[] = [
    ...pageCommands,
    ...createCommands(
      models.map((model) => ({
        metadata: model.data,
        allowed:
          Boolean(model.data?.resource) &&
          !creators.get(model.data!.resource!.model) &&
          canCreate(model.data!),
      })),
    ),
  ];
  const help: Command[] = [
    {
      id: "help:shortcuts",
      group: "Help",
      label: "Keyboard shortcuts",
      run: openShortcutSheet,
      shortcut: "sheet",
    },
  ];
  const commands: Row[] = [
    ...actions.filter(named),
    ...matchPages(navigationCommands(services.navigation.apps), text),
    ...help.filter(named),
  ].map((command) => ({
    kind: "command",
    id: command.id,
    label: command.label,
    context: command.context ?? "",
    route: command.route ?? "",
    group: command.group,
    run: command.run,
    shortcut: command.shortcut,
  }));
  const searched = text.length >= 2 && committed === query.trim();
  const found: Row[] = [...(searched ? (hits.data?.results ?? []) : [])]
    .sort((a, b) => rank(a.kind) - rank(b.kind))
    .map((hit) => ({ ...hit, group: kindLabel(hit.kind) }));
  // Below the pages: the first row stays the same page when the server answers.
  const settings = found.filter((hit) => hit.kind === "setting");
  const hitRows = found.filter((hit) => hit.kind !== "setting");
  const recents: Row[] = pins.map((entry) => ({
    kind: entry.kind,
    id: entry.object_id,
    label: entry.label,
    context: entry.pinned ? "Pinned" : "Recent",
    group: entry.pinned ? "Pinned" : "Recent",
    route: entry.route,
  }));
  const record = commands.filter((command) => command.group === "This record");
  const others = commands.filter((command) => command.group !== "This record");
  const rows: Row[] = text
    ? [...record, ...hitRows, ...others, ...settings]
    : [...record, ...recents, ...others];
  const active = rows[Math.min(selected, rows.length - 1)];
  // The hit under the pointer or the arrow keys is the one about to open.
  useEffect(() => {
    if (open && active?.route) prefetch.path(active.route);
  }, [open, active?.route, prefetch]);
  useEffect(() => {
    if (open && rows.length)
      document
        .getElementById(`global-hit-${Math.min(selected, rows.length - 1)}`)
        ?.scrollIntoView?.({ block: "nearest" });
  }, [selected, open, rows.length]);
  const pinned =
    active &&
    pins.find(
      (entry) =>
        entry.kind === active.kind &&
        String(entry.object_id) === String(active.id),
    )?.pinned;
  function choose(hit: Row) {
    setOpen(false);
    if (hit.kind === "command") setQuery("");
    if (hit.run) hit.run();
    else openAction(hit.route);
  }
  async function pin(target = active, force?: boolean) {
    if (!target) return;
    const wanted = force ?? !pinned;
    const subject = target;
    const same = (entry: NavigationEntry) =>
      entry.kind === target.kind && entry.object_id === Number(target.id);
    // The pin shows at once; a refusal puts it back (lib/optimistic.ts).
    const saved = await optimistic<{ results: NavigationEntry[] }, unknown>(
      services.queryClient,
      entriesQuery.queryKey,
      {
        apply: (current) => ({
          results: current.results.some(same)
            ? current.results.map((entry) =>
                same(entry) ? { ...entry, pinned: wanted } : entry,
              )
            : [
                ...current.results,
                {
                  id: -1,
                  kind: target.kind as NavigationEntry["kind"],
                  object_id: Number(target.id),
                  label: target.label,
                  route: target.route,
                  pinned: wanted,
                },
              ],
        }),
        send: () =>
          services.data.write("/api/v1/navigation-entries", "POST", {
            kind: target.kind,
            object_id: Number(target.id),
            pinned: wanted,
          }),
      },
    );
    if (saved) await entries.refetch();
    // Unpinning is reversible with a second request, so no confirmation: an undo toast instead.
    if (saved && !wanted)
      notifyUndo(`${subject.label} unpinned.`, {
        undo: () => {
          void pin(subject, true);
        },
      });
  }
  // The field's key handling reads the latest rows and choose from here.
  useEffect(() => {
    menu.current = { rows, choose };
  });
  return (
    <Popover
      ref={popover}
      triggerRef={input}
      isOpen={open}
      onOpenChange={setOpen}
      isNonModal
      // drawn inside the header's search box, so it stays at its field while the page moves
      UNSTABLE_portalContainer={box.current ?? undefined}
      placement="bottom start"
      className={styles.searchPopover}
    >
      <div
        className={styles.searchResults}
        tabIndex={0}
        // a click on a result must not move focus off the field
        onMouseDown={(event) => event.preventDefault()}
      >
        <h2>{query.trim() ? "Search results" : "Commands"}</h2>
        <div
          id="global-results"
          // The field points at the list only while the list is in the page.
          ref={(list) => setCount(list ? rows.length : 0)}
          role={rows.length > 0 ? "listbox" : undefined}
          aria-label={rows.length > 0 ? "Search results" : undefined}
        >
          {rows.map((hit, index) => (
            <div key={`${hit.kind}:${hit.id}:${hit.group}`} role="presentation">
              {(index === 0 || rows[index - 1].group !== hit.group) && (
                <h3 role="presentation">{hit.group}</h3>
              )}
              <div
                id={`global-hit-${index}`}
                role="option"
                aria-selected={index === Math.min(selected, rows.length - 1)}
                className={styles.searchHit}
                onPointerMove={() => setSelected(index)}
                onClick={() => choose(hit)}
              >
                <span>{hit.label}</span>
                {hit.shortcut ? (
                  <Kbd id={hit.shortcut} />
                ) : hit.kind === "command" ? (
                  hit.context && <small>{hit.context}</small>
                ) : (
                  (hit.context || kindLabel(hit.kind)) !== hit.group && (
                    <small>{hit.context || kindLabel(hit.kind)}</small>
                  )
                )}
              </div>
            </div>
          ))}
        </div>
        {rows.length === 0 && (
          <p role="status">
            {query.trim()
              ? query.trim().length < 2
                ? "Type at least two characters."
                : hits.isPending
                  ? "Searching…"
                  : hits.error
                    ? "Could not search. Try again."
                    : "Nothing matches this search."
              : entries.isPending
                ? ""
                : entries.error
                  ? "Could not load pinned and recent items."
                  : "Open a project or server to find it here."}
          </p>
        )}
        {active && ["project", "host"].includes(active.kind) && !active.run && (
          <div className={styles.pinRow}>
            <Button onPress={() => void pin(active)}>
              {pinned ? "Unpin" : "Pin"} {active.label}
            </Button>
          </div>
        )}
      </div>
    </Popover>
  );
}
function rank(kind: string) {
  return kind === "project" ? 0 : kind === "host" ? 1 : 2;
}
function kindLabel(kind: string) {
  return (
    (
      {
        project: "Projects",
        host: "Servers",
        environment: "Environments",
        client: "Clients",
        resource: "Found items",
        operation: "Operations",
        setting: "Settings",
        page: "Pages",
      } as Record<string, string>
    )[kind] ?? "Other results"
  );
}
