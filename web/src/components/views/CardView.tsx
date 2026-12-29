import { Link } from "@tanstack/react-router";
import { CardTag, Status, text, Time } from "./Fields";
import type { CollectionProps } from "./CollectionView";
import type { Look } from "../../lib/view-types";
import { Icon } from "./Icon";
import { EmptyState } from "./EmptyState";
import styles from "./Layouts.module.css";

const COMPACT_OVER = 8;
function statusIcons(statuses: string[], looks: Record<string, Look> = {}) {
  // More than COMPACT_OVER entries: one icon per distinct status with its count.
  const compact = statuses.length > COMPACT_OVER;
  const counts = new Map<string, number>();
  for (const s of statuses) counts.set(s, (counts.get(s) ?? 0) + 1);
  const entries: [string, number | null][] = compact
    ? [...counts]
    : statuses.map((s) => [s, null]);
  return entries.map(([status, count], index) => {
    const look = looks[status];
    const word = look?.label ?? status;
    const label = count === null ? word : `${count} ${word.toLowerCase()}`;
    return (
      <span
        key={index}
        className={styles.dotGroup}
        data-status={status}
        data-tone={look?.tone ?? "neutral"}
      >
        <span
          className={styles.statusIcon}
          role="img"
          aria-label={label}
          title={label}
        >
          <Icon name={look?.icon ?? "unknown"} />
        </span>
        {/* a count never stands without its word */}
        {count !== null && <span aria-hidden="true">{label}</span>}
        {/* a lone icon also shows its word, so colour is never the only cue */}
        {statuses.length === 1 && <span aria-hidden="true">{word}</span>}
      </span>
    );
  });
}
export default function CardView({
  rows,
  card,
  open,
  prefetch,
  node,
  route,
  filtered,
}: CollectionProps) {
  if (!card) return null;
  return rows.length ? (
    <ul className={styles.cards} aria-label={node.label} data-grid="cards">
      {rows.map((row) => (
        <li key={row.id}>
          <Link
            to={`${route}/${row.id}`}
            onPointerEnter={() => prefetch(row)}
            onFocus={() => prefetch(row)}
            onClick={(event) => {
              if (
                !event.ctrlKey &&
                !event.metaKey &&
                !event.shiftKey &&
                event.button === 0
              ) {
                event.preventDefault();
                open(row, event.detail !== 0);
              }
            }}
          >
            <span className={styles.cardHead}>
              {card.icon && (
                <span className={styles.cardIcon}>
                  <Icon name={card.icon} />
                </span>
              )}
              <strong>{text(row[card.title])}</strong>
            </span>
            {card.secondary && <small>{text(row[card.secondary])}</small>}
            <span className={styles.dots}>
              {card.statuses && !!row[card.statuses] && (
                <span
                  className={styles.dots}
                  aria-label={card.status_label ?? "Status"}
                  // one sign: it is marked as a status here, a list of signs marks each
                  data-status={
                    Array.isArray(row[card.statuses])
                      ? undefined
                      : text(row[card.statuses])
                  }
                >
                  {Array.isArray(row[card.statuses]) ? (
                    statusIcons(row[card.statuses] as string[], card.looks)
                  ) : (
                    <Status
                      value={row[card.statuses]}
                      // a computed status sends its look with the row
                      look={
                        (row[`${card.statuses}_look`] as Look | undefined) ??
                        card.looks?.[text(row[card.statuses])]
                      }
                    />
                  )}
                </span>
              )}
              <CardTag card={card} row={row} />
            </span>
            {card.time && (
              <small>
                {card.time_label}: <Time value={row[card.time]} />
              </small>
            )}
            {card.count && (
              <span className={styles.cardCount}>
                {text(row[card.count])}{" "}
                {(Number(row[card.count]) === 1
                  ? (card.count_label_singular ?? card.count_label)
                  : card.count_label
                ).toLowerCase()}
              </span>
            )}
          </Link>
        </li>
      ))}
    </ul>
  ) : (
    <EmptyState match={filtered} list={node} />
  );
}
