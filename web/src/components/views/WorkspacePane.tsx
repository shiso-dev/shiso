import { usePageLocation } from "../../lib/use-page-location";
import { Link } from "@tanstack/react-router";
import type { Crumb } from "../../lib/navigation";
import type { RecordData, ViewMetadata } from "../../lib/view-types";
import { recordName } from "../../lib/record-name";
import { Icon } from "./Icon";
import { text } from "./Fields";
import { EmptyState } from "./EmptyState";
import viewStyles from "./Views.module.css";
import shellStyles from "../Shell.module.css";
import styles from "./Layouts.module.css";

type Spec = NonNullable<ViewMetadata["workspace"]>;
const label = (group: string) =>
  group ? group[0].toUpperCase() + group.slice(1) : "";

const itemIcon = (spec: Spec, group: string) =>
  spec.item_icon === "group" ? (spec.group_icons[group] ?? "") : spec.item_icon;

/** The workspace's item list: fixed or derived groups, a filter box on long panes and, where the
 * declaration and the role allow it, a "+" that adds a child to a group. */
export function WorkspacePane({
  spec,
  childLabel,
  rows,
  context,
  selected,
  filter,
  setFilter,
  choose,
  add,
  scan,
  more,
}: {
  spec: Spec;
  childLabel: string;
  rows: RecordData[];
  context?: string;
  selected?: RecordData;
  filter: string;
  setFilter: (value: string) => void;
  choose: (child: string) => void;
  add?: (group: string) => void;
  /** What an unscanned server shows in its `group` instead of "None yet". */
  scan?: {
    group: string;
    label: string;
    allowed: boolean;
    started: boolean;
    run: () => void;
  };
  /** A link to the full list of a group that is too long for the pane. */
  more?: {
    group: string;
    label: string;
    to: string;
    count: number;
    shown: number;
    parameters: Record<string, string>;
    crumb: Crumb;
  };
}) {
  const location = usePageLocation();
  const fixed = spec.groups.length > 0;
  const named = (row: RecordData) => recordName(row, spec.title, context, true);
  const groups = fixed
    ? spec.groups
    : [...new Set(rows.map((row) => text(row[spec.group_by])))];
  const needle = filter.toLowerCase();
  const matches = rows.filter((row) =>
    named(row).toLowerCase().includes(needle),
  );
  return (
    <aside className={styles.pane} aria-label="Workspace items">
      {rows.length > 8 && (
        <div className={styles.paneFilter}>
          <label className={shellStyles.srOnly} htmlFor="workspace-filter">
            Filter {spec.resource.label.toLowerCase()}
          </label>
          <input
            id="workspace-filter"
            type="search"
            className={viewStyles.searchInput}
            placeholder={`Filter ${spec.resource.label.toLowerCase()}`}
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
          />
        </div>
      )}
      {groups.map((group) => {
        const all = matches.filter((row) => text(row[spec.group_by]) === group);
        // a long group shows its first items and the link to the rest
        const items =
          more && group === more.group ? all.slice(0, more.shown) : all;
        const empty = spec.show_empty_groups && !filter && !items.length;
        return items.length || empty ? (
          <div className={styles.paneGroup} key={`${group}:${Boolean(filter)}`}>
            <details open>
              <summary>
                <Icon name="caret" />
                {spec.group_icons[group] && (
                  <span className={styles.paneGroupIcon}>
                    <Icon name={spec.group_icons[group]} />
                  </span>
                )}
                <span className={styles.paneLabel}>
                  {label(group) || "Other"}
                </span>
                <span className={styles.paneCount}>({items.length})</span>
              </summary>
              {empty &&
                (scan && group === scan.group ? (
                  <ScanPrompt scan={scan} />
                ) : (
                  <p className={viewStyles.muted}>None yet</p>
                ))}
              <ul>
                {items.map((row) => (
                  <li key={row.id}>
                    <Link
                      to={location.pathname}
                      search={() => ({
                        view: "workspace",
                        child: String(row.id),
                      })}
                      aria-current={
                        selected?.id === row.id ? "page" : undefined
                      }
                      onClick={(event) => {
                        if (
                          !event.ctrlKey &&
                          !event.metaKey &&
                          !event.shiftKey
                        ) {
                          event.preventDefault();
                          choose(String(row.id));
                        }
                      }}
                    >
                      {itemIcon(spec, group) && (
                        <span className={styles.paneItemIcon}>
                          <Icon name={itemIcon(spec, group)} />
                        </span>
                      )}
                      <span
                        className={styles.dot}
                        data-status={
                          (
                            row[spec.problem] as
                              { freshness?: string } | undefined
                          )?.freshness ?? "unknown"
                        }
                        aria-hidden="true"
                      />
                      <span className={styles.paneName} title={named(row)}>
                        {named(row)}
                      </span>
                    </Link>
                  </li>
                ))}
              </ul>
              {more && group === more.group && (
                <Link
                  className={viewStyles.button}
                  to={more.to}
                  search={() => more.parameters}
                  state={{
                    pointer: false,
                    navigationKind: "breadcrumb",
                    breadcrumbs: [
                      ...(location.state.breadcrumbs ?? []),
                      more.crumb,
                    ],
                  }}
                >
                  {more.label} {more.count}
                </Link>
              )}
            </details>
            {add && (
              <button
                type="button"
                className={`${viewStyles.iconButton} ${styles.paneAdd}`}
                aria-label={`Add a ${group} ${childLabel.toLowerCase()}`}
                onClick={() => add(group)}
              >
                <Icon name="plus" />
              </button>
            )}
          </div>
        ) : null;
      })}
      {rows.length === 0 && !spec.show_empty_groups && (
        <EmptyState>No {spec.resource.label.toLowerCase()} yet.</EmptyState>
      )}
      {filter && matches.length === 0 && (
        <EmptyState match>No items match this filter.</EmptyState>
      )}
    </aside>
  );
}

function ScanPrompt({
  scan,
}: {
  scan: NonNullable<Parameters<typeof WorkspacePane>[0]["scan"]>;
}) {
  if (scan.started) return <p className={viewStyles.muted}>Scan running…</p>;
  if (!scan.allowed) return <p className={viewStyles.muted}>Not scanned yet</p>;
  return (
    <button type="button" className={viewStyles.button} onClick={scan.run}>
      {scan.label}
    </button>
  );
}
