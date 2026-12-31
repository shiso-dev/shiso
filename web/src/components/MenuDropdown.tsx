import { Fragment, useEffect, useRef, type ReactNode } from "react";
import {
  Button,
  Header,
  Menu,
  MenuItem,
  MenuSection,
  MenuTrigger,
  RouterProvider,
  Separator,
  SubmenuTrigger,
  Text,
} from "react-aria-components";
import { Popover } from "./ui/Popover";
import { useOpenAction } from "../lib/open-action";
import { openHref } from "../lib/server-path";
import { inSafeTriangle, type Point } from "../lib/safe-triangle";
import { Icon } from "./views/Icon";
import { Kbd } from "./ui/Kbd";
import type { ShortcutId } from "../lib/shortcuts";
import styles from "./MenuDropdown.module.css";

export interface DropdownItem {
  key: string;
  label: string;
  href?: string;
  current?: boolean;
  onAction?: () => void;
  separator?: boolean;
  /** Set (also to ""), the label and the description take one line each. It stands before the
   * label and is the first to be cut short. */
  lead?: string;
  /** A second line under the label. */
  description?: string;
  /** Reachable, so its description is read, but it does nothing and the menu stays. */
  disabled?: boolean;
  /** A registered shortcut that does the same: its keys show at the right of the item. */
  shortcut?: ShortcutId;
  /** Entries of a submenu that opens beside this item. */
  children?: DropdownItem[];
  /** The heading it sits under; the entries of one heading follow each other. */
  section?: { key: string; label: string };
}

/** While a submenu is open, a pointer heading diagonally toward it must not be taken by the items
 * it crosses (they would close the submenu). One guard for every menu (feature 18). */
function useSafeTriangle(menu: React.RefObject<HTMLDivElement | null>) {
  useEffect(() => {
    let last: Point | null = null;
    let inside = false;
    const submenu = () => {
      const open = menu.current?.querySelector('[aria-expanded="true"]');
      const id = open?.getAttribute("aria-controls");
      return id ? document.getElementById(id)?.closest("[data-trigger]") : null;
    };
    const track = (event: PointerEvent) => {
      const point = { x: event.clientX, y: event.clientY };
      const box = submenu()?.getBoundingClientRect();
      inside = Boolean(last && box && inSafeTriangle(point, last, box));
      last = point;
    };
    const guard = (event: Event) => {
      const target = event.target as Element | null;
      const item = target?.closest?.('[role="menuitem"]');
      if (
        inside &&
        item &&
        menu.current?.contains(item) &&
        !item.matches('[aria-expanded="true"]')
      ) {
        event.stopPropagation();
      }
    };
    const types = [
      "pointerover",
      "pointerenter",
      "pointermove",
      "mouseover",
      "mouseenter",
      "mousemove",
    ];
    document.addEventListener("pointermove", track, true);
    for (const type of types) document.addEventListener(type, guard, true);
    return () => {
      document.removeEventListener("pointermove", track, true);
      for (const type of types) document.removeEventListener(type, guard, true);
    };
  }, [menu]);
}

export function MenuDropdown({
  label,
  trigger,
  triggerClass,
  items,
  header,
  placement = "bottom start",
  current = false,
  onIntent,
}: {
  label: string;
  trigger: ReactNode;
  triggerClass?: string;
  items: DropdownItem[];
  /** The page being shown is one of this menu's items, so the trigger says where the user is. */
  current?: boolean;
  header?: ReactNode;
  placement?: "bottom start" | "bottom end";
  /** The pointer or the focus is on the trigger: time to read what the menu will show. */
  onIntent?: () => void;
}) {
  const keyboard = useRef(false);
  return (
    <MenuTrigger>
      <Button
        className={triggerClass}
        aria-label={typeof trigger === "string" ? trigger : label}
        aria-current={current ? "page" : undefined}
        onHoverStart={onIntent}
        onFocus={onIntent}
        onPointerDownCapture={() => {
          keyboard.current = false;
        }}
        onKeyDown={() => {
          keyboard.current = true;
        }}
      >
        {trigger}
      </Button>
      <Popover className={styles.popover} placement={placement}>
        {header && <div className={styles.header}>{header}</div>}
        <DropdownMenu label={label} items={items} keyboard={keyboard} />
      </Popover>
    </MenuTrigger>
  );
}

/** The entries in order, those of one heading together. */
export function headed(items: DropdownItem[]) {
  const groups: {
    section: DropdownItem["section"];
    entries: DropdownItem[];
  }[] = [];
  for (let item of items) {
    const last = groups[groups.length - 1];
    // An entry after a heading's group would read as part of it: a line says it is not.
    if (last?.section && !item.section) item = { ...item, separator: true };
    if (last && last.section?.key === item.section?.key)
      last.entries.push(item);
    else groups.push({ section: item.section, entries: [item] });
  }
  return groups;
}

function entry(item: DropdownItem) {
  const cut = item.lead !== undefined;
  return (
    <Fragment key={item.key}>
      {item.separator && <Separator className={styles.separator} />}
      {item.children ? (
        <SubmenuTrigger>
          <MenuItem
            id={item.key}
            textValue={item.label}
            className={styles.item}
          >
            {item.label}
            <Icon name="caret" />
          </MenuItem>
          <Popover className={styles.popover} data-trigger="SubmenuTrigger">
            <Menu className={styles.menu} aria-label={item.label}>
              {item.children.map((child) => (
                <MenuItem
                  key={child.key}
                  id={child.key}
                  textValue={child.label}
                  onAction={child.onAction}
                  className={styles.item}
                >
                  {child.label}
                </MenuItem>
              ))}
            </Menu>
          </Popover>
        </SubmenuTrigger>
      ) : (
        <MenuItem
          id={item.key}
          textValue={`${item.lead ?? ""}${item.label}`}
          href={item.href}
          onAction={item.disabled ? undefined : item.onAction}
          shouldCloseOnSelect={item.disabled ? false : undefined}
          render={(props) =>
            "href" in props ? (
              <a {...props} aria-current={item.current ? "page" : undefined} />
            ) : (
              <div
                {...props}
                aria-current={item.current ? "page" : undefined}
                aria-disabled={item.disabled || undefined}
              />
            )
          }
          className={styles.item}
        >
          {item.description ? (
            <span className={styles.lines}>
              <Text slot="label" className={cut ? styles.parts : undefined}>
                {cut ? (
                  <>
                    <span>{item.lead}</span>
                    {/* not drawn in a flex row: it keeps the two words apart when read aloud */}
                    {item.lead && " "}
                    <span>{item.label}</span>
                  </>
                ) : (
                  item.label
                )}
              </Text>
              <Text
                slot="description"
                className={`${styles.description} ${cut ? styles.cut : ""}`}
              >
                {item.description}
              </Text>
            </span>
          ) : (
            item.label
          )}
          {item.shortcut && <Kbd id={item.shortcut} />}
        </MenuItem>
      )}
    </Fragment>
  );
}

function DropdownMenu({
  label,
  items,
  keyboard,
}: {
  label: string;
  items: DropdownItem[];
  keyboard: React.RefObject<boolean>;
}) {
  const menu = useRef<HTMLDivElement>(null);
  const openAction = useOpenAction();
  useSafeTriangle(menu);
  useEffect(() => {
    const frame = requestAnimationFrame(() => {
      const target = keyboard.current
        ? (menu.current?.querySelector<HTMLElement>('[aria-current="page"]') ??
          menu.current?.querySelector<HTMLElement>('[role="menuitem"]'))
        : menu.current;
      target?.focus();
    });
    return () => cancelAnimationFrame(frame);
  }, [keyboard]);
  return (
    <RouterProvider navigate={(href) => openHref(href, openAction)}>
      <Menu
        ref={menu}
        autoFocus={false}
        aria-label={label}
        render={(props) => <div {...props} aria-labelledby={undefined} />}
        className={styles.menu}
      >
        {headed(items).map(({ section, entries }) =>
          section ? (
            <MenuSection key={section.key} className={styles.section}>
              <Header className={styles.title}>{section.label}</Header>
              {entries.map(entry)}
            </MenuSection>
          ) : (
            entries.map(entry)
          ),
        )}
      </Menu>
    </RouterProvider>
  );
}
