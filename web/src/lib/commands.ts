import { useEffect, useRef, useSyncExternalStore } from "react";
import type { ShortcutId } from "./shortcuts";
import type { ViewMetadata } from "./view-types";

/** One entry of the command menu (U5r3b, feature 3). The menu lists commands from three
 * sources: the side-menu navigation, "create" for models that allow it, and what the open page
 * registers here (a record's allowed actions). All are trimmed by permissions before they get
 * here, so the menu never offers a refused action. */
export interface Command {
  id: string;
  group: string;
  label: string;
  /** The menu a page is in ("App / Heading"): shown beside it and searched with it. */
  context?: string;
  /** Opened like a menu click (decisions 0081, 0131). */
  route?: string;
  run?: () => void;
  shortcut?: ShortcutId;
}

interface NavApp {
  label?: string;
  items: {
    key: string;
    label: string;
    route: string;
    section?: { label: string };
  }[];
}

export const GROUP_RECORD = "This record";
export const GROUP_CREATE = "Create";
export const GROUP_GO = "Go to";

export function navigationCommands(apps: NavApp[]): Command[] {
  return apps.flatMap((app) =>
    app.items.map((item) => ({
      id: `go:${item.key}`,
      group: GROUP_GO,
      label: item.label,
      context:
        [app.label, item.section?.label].filter(Boolean).join(" / ") ||
        undefined,
      route: item.route,
    })),
  );
}

/** The "Go to" rows for what was typed (lower case): those named so first, then those found only
 * by the menu they are in. A row does not say its own name twice ("Incidents, Incidents"). */
export function matchPages(pages: Command[], text: string): Command[] {
  const has = (value = "") => value.toLowerCase().includes(text);
  return [
    ...pages.filter((page) => has(page.label)),
    ...pages.filter((page) => !has(page.label) && has(page.context)),
  ].map((page) =>
    page.context === page.label ? { ...page, context: undefined } : page,
  );
}

/** A model whose metadata allows create (`allowed`: canCreate, and no guided dialog the menu
 * cannot open). Its label is the singular ("Client"), under "Create". */
export function createCommands(
  models: { metadata?: ViewMetadata; allowed: boolean }[],
): Command[] {
  return models.flatMap(({ metadata, allowed }) =>
    metadata?.resource && allowed
      ? [
          {
            id: `create:${metadata.resource.model}`,
            group: GROUP_CREATE,
            label: metadata.form.label,
            route: `${metadata.resource.route}/new`,
          },
        ]
      : [],
  );
}

const owners = new Map<object, Command[]>();
let all: Command[] = [];
const listeners = new Set<() => void>();
function publish() {
  all = [...owners.values()].flat();
  listeners.forEach((listener) => listener());
}

/** Registers the open page's commands while it is mounted. */
export function usePageCommands(commands: Command[]) {
  const latest = useRef(commands);
  latest.current = commands;
  const signature = commands.map((c) => `${c.id}:${c.label}`).join("|");
  useEffect(() => {
    const owner = {};
    owners.set(
      owner,
      latest.current.map((command) => ({
        ...command,
        run: () => latest.current.find((c) => c.id === command.id)?.run?.(),
      })),
    );
    publish();
    return () => {
      owners.delete(owner);
      publish();
    };
  }, [signature]);
}

export function usePageCommandList(): Command[] {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    () => all,
  );
}
