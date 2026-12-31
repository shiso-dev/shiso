import { useEffect, useRef, useState } from "react";
import { Popover } from "../ui/Popover";
import { OVER_PANEL, useDismissOutside } from "../../lib/use-dismiss-outside";
import type { ViewNode } from "../../lib/view-types";
import SavedFilters from "./SavedFilters";
import { CustomFilter } from "./CustomFilter";
import { Select } from "../ui/Select";
import styles from "./Views.module.css";

export default function SearchPanel({
  filters,
  triggerRef,
  container,
  groups,
  params,
  node,
  model,
  search,
  autoFocus,
  close,
  dismiss,
  searchFor,
  change,
  applySaved,
}: {
  filters: ViewNode[];
  triggerRef: React.RefObject<HTMLDivElement | null>;
  /** Where the panel is drawn when the list's bar is hosted in the page's top line. */
  container: HTMLElement | null;
  groups: NonNullable<ViewNode["group_by"]>;
  params: URLSearchParams;
  node?: ViewNode;
  model?: string;
  search: string;
  autoFocus: boolean;
  close: () => void;
  dismiss: () => void;
  searchFor: (field?: string) => void;
  change: (values: Record<string, string | undefined>) => void;
  applySaved?: (
    values: Record<string, string | undefined>,
    notice: string,
  ) => void;
}) {
  const [custom, setCustom] = useState(false);
  const [customGroup, setCustomGroup] = useState(false);
  const active = (params.get("filter") ?? "").split(",").filter(Boolean);
  const panel = useRef<HTMLElement>(null);
  const popover = useRef<HTMLDivElement>(null);
  useDismissOutside([popover, triggerRef], dismiss);
  useEffect(() => {
    if (autoFocus) panel.current?.querySelector<HTMLElement>("button")?.focus();
  }, [autoFocus]);
  return (
    <Popover
      ref={popover}
      triggerRef={triggerRef}
      isNonModal
      // react-aria closes a non-modal popover when the page scrolls. So the popover is told it is
      // open (the panel is only drawn then), and every close it asks for passes except that one.
      isOpen
      onOpenChange={() => {
        if (window.event?.type !== "scroll") dismiss();
      }}
      // Drawn inside the list's bar, so it moves or stays stuck with its box, in the same frame.
      UNSTABLE_portalContainer={container ?? undefined}
      className={`${styles.popover} ${styles.toolsPopover} ${styles.searchPopover}`}
      placement="bottom start"
      // the library's own number would put the panel above a window opened from a field in it
      style={{ zIndex: "var(--layer-popover)" }}
      shouldCloseOnInteractOutside={(element) =>
        !element.closest(`.${styles.searchBox}, ${OVER_PANEL}`)
      }
    >
      <section
        id="list-search-panel"
        ref={panel}
        role="dialog"
        aria-label="Search options"
        className={styles.searchPanel}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            event.stopPropagation();
            close();
          }
        }}
      >
        <>
          {search && (
            <div
              className={styles.searchSuggestions}
              // the arrows walk them; up from the first goes back to the box, and so does
              // typing: the key then lands there
              onKeyDown={(event) => {
                const box = triggerRef.current?.querySelector("input");
                if (
                  event.key.length === 1 ||
                  ["Backspace", "Delete"].includes(event.key)
                )
                  box?.focus({ preventScroll: true });
                if (!["ArrowDown", "ArrowUp"].includes(event.key)) return;
                event.preventDefault();
                const buttons = [
                  ...event.currentTarget.querySelectorAll("button"),
                ];
                const next =
                  buttons.indexOf(event.target as HTMLButtonElement) +
                  (event.key === "ArrowDown" ? 1 : -1);
                if (next < 0) box?.focus({ preventScroll: true });
                else buttons[next]?.focus();
              }}
            >
              <button className={styles.panelItem} onClick={() => searchFor()}>
                Search all fields for: <b>{search}</b>
              </button>
              {node?.search_options?.map((field) => (
                <button
                  className={styles.panelItem}
                  key={field.key}
                  onClick={() => searchFor(field.key)}
                >
                  Search {field.label.toLowerCase()} for: <b>{search}</b>
                </button>
              ))}
            </div>
          )}
          <div className={styles.searchColumns}>
            {(filters.length > 0 || !!node?.filter_options?.length) && (
              <PanelColumn label="Filters">
                {filters.map((filter, index) => (
                  <button
                    key={filter.key}
                    data-panel-item
                    tabIndex={index === 0 ? 0 : -1}
                    className={styles.panelItem}
                    aria-pressed={active.includes(filter.key)}
                    onClick={() =>
                      change({
                        filter:
                          (active.includes(filter.key)
                            ? active.filter((key) => key !== filter.key)
                            : [...active, filter.key]
                          ).join(",") || undefined,
                      })
                    }
                  >
                    {filter.label}
                  </button>
                ))}
                {!!node?.filter_options?.length && (
                  <>
                    <hr />
                    <button
                      data-panel-item
                      tabIndex={filters.length ? -1 : 0}
                      className={styles.panelItem}
                      onClick={() => setCustom(!custom)}
                    >
                      Add custom filter
                    </button>
                    {custom && (
                      <CustomFilter
                        fields={node.filter_options}
                        apply={(leaf) => {
                          const previous: unknown[] = JSON.parse(
                            params.get("domain") ?? "[]",
                          );
                          change({
                            domain: JSON.stringify(
                              previous.length
                                ? ["&", ...previous, leaf]
                                : [leaf],
                            ),
                          });
                          setCustom(false);
                        }}
                      />
                    )}
                  </>
                )}
              </PanelColumn>
            )}
            {groups.length > 0 && (
              <PanelColumn label="Group by">
                {groups.map((group, index) => (
                  <button
                    data-panel-item
                    tabIndex={index === 0 ? 0 : -1}
                    className={styles.panelItem}
                    aria-pressed={
                      params.get("group_by")?.split(":")[0] === group.key
                    }
                    key={group.key}
                    onClick={() =>
                      change({
                        group_by:
                          params.get("group_by")?.split(":")[0] === group.key
                            ? undefined
                            : group.periods
                              ? `${group.key}:month`
                              : group.key,
                        expanded: undefined,
                      })
                    }
                  >
                    {group.label}
                  </button>
                ))}
                {groups
                  .filter(
                    (group) =>
                      group.periods &&
                      params.get("group_by")?.split(":")[0] === group.key,
                  )
                  .map((group) => (
                    <label key={group.key} className={styles.builder}>
                      {group.label} by
                      <Select
                        label={`${group.label} period`}
                        value={params.get("group_by")?.split(":")[1] ?? "month"}
                        options={group.periods!.map((period) => ({
                          value: period,
                          label: period[0].toUpperCase() + period.slice(1),
                        }))}
                        onChange={(period) =>
                          change({
                            group_by: `${group.key}:${period}`,
                            expanded: undefined,
                          })
                        }
                      />
                    </label>
                  ))}
                {!!groups.length && (
                  <>
                    <hr />
                    <button
                      data-panel-item
                      tabIndex={-1}
                      className={styles.panelItem}
                      onClick={() => setCustomGroup(!customGroup)}
                    >
                      Add custom group
                    </button>
                    {customGroup && (
                      <label className={styles.builder}>
                        Group by field
                        <Select
                          label="Group by field"
                          value=""
                          placeholder="Choose a field"
                          options={groups.map((group) => ({
                            value: group.key,
                            label: group.label,
                          }))}
                          onChange={(selected) => {
                            if (selected) {
                              change({
                                group_by: groups.find(
                                  (group) => group.key === selected,
                                )?.periods
                                  ? `${selected}:month`
                                  : selected,
                                expanded: undefined,
                              });
                              setCustomGroup(false);
                            }
                          }}
                        />
                      </label>
                    )}
                  </>
                )}
              </PanelColumn>
            )}
            {model && node && applySaved && (
              <PanelColumn label="Favourites">
                <SavedFilters
                  model={model}
                  params={params}
                  shared={node.shared_filters ?? false}
                  apply={(values, notice) => {
                    applySaved(values, notice);
                    close();
                  }}
                />
              </PanelColumn>
            )}
          </div>
        </>
      </section>
    </Popover>
  );
}
function PanelColumn({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <section
      aria-label={label}
      className={styles.panelColumn}
      onKeyDown={(event) => {
        if (
          !["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key) ||
          !(event.target as HTMLElement).matches("[data-panel-item]")
        )
          return;
        const buttons = [
          ...event.currentTarget.querySelectorAll<HTMLButtonElement>(
            "[data-panel-item]",
          ),
        ];
        const index = buttons.indexOf(event.target as HTMLButtonElement);
        const next =
          event.key === "Home"
            ? 0
            : event.key === "End"
              ? buttons.length - 1
              : (index +
                  (event.key === "ArrowDown" ? 1 : -1) +
                  buttons.length) %
                buttons.length;
        event.preventDefault();
        buttons.forEach((button, at) => {
          button.tabIndex = at === next ? 0 : -1;
        });
        buttons[next]?.focus();
      }}
    >
      <h2>{label}</h2>
      {children}
    </section>
  );
}
