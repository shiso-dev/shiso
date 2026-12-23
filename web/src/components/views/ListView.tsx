import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link } from "@tanstack/react-router";
import {
  Cell,
  Checkbox,
  Column,
  ColumnResizer,
  ResizableTableContainer,
  Row,
  Table,
  TableBody,
  TableHeader,
} from "react-aria-components";
import type { RecordData, ViewNode } from "../../lib/view-types";
import { FieldValue, text } from "./Fields";
import { Icon } from "./Icon";
import { EmptyState } from "./EmptyState";
import styles from "./Views.module.css";
import layout from "./MobileRows.module.css";
import { recordName } from "../../lib/record-name";
import type { Selection } from "./Selection";
import { lengthTokens } from "../../lib/length-tokens";
import { NARROW_COLUMN_WEIGHT } from "../../lib/limits";

const NO_COLUMNS: ViewNode[] = [];

/** A value with nothing to show: a phone card leaves out its labelled row. */
const blank = (value: unknown) =>
  value == null || value === "" || (Array.isArray(value) && !value.length);

export function ListView({
  node,
  rows,
  route,
  ordering,
  sort,
  open,
  prefetch,
  filtered = false,
  recordField,
  columnControl,
  routeField,
  describedBy,
  selection,
}: {
  node: ViewNode;
  rows: RecordData[];
  route: string;
  ordering: string;
  sort: (field: string) => void;
  open: (record: RecordData, pointer: boolean) => void;
  prefetch: (record: RecordData) => void;
  filtered?: boolean;
  recordField?: string;
  columnControl?: React.ReactNode;
  routeField?: string;
  describedBy?: string;
  /** Ticking rows, when the list declares a bulk action; rows that cannot take it stay unticked. */
  selection?: Selection;
}) {
  const columns = node.children ?? NO_COLUMNS;
  // Tokens do not change while the list is shown: read them once, not on every render.
  const sizes = useMemo(
    () =>
      lengthTokens([
        "--column-min",
        "--column-max",
        "--column-initial",
        "--column-last-min",
        "--column-status-min",
        "--space-8",
        "--space-12",
      ]),
    [],
  );
  const labelField = recordField ?? columns[0]?.field ?? "";
  const weight = (col: ViewNode) =>
    col.weight ??
    (col.widget === "number" ||
    col.widget === "status" ||
    col.widget === "environment_type"
      ? NARROW_COLUMN_WEIGHT
      : col.field === labelField
        ? 2
        : 1);
  const [widths, setWidths] = useState<Map<string, number>>(new Map());
  const pointer = useRef(false);
  const frame = useRef<HTMLDivElement>(null);
  // A last column of numbers needs no room for text: it keeps the initial column width.
  const lastMin =
    columns.at(-1)?.widget === "number"
      ? sizes["--column-initial"]
      : sizes["--column-last-min"];
  const lastKey = columns.at(-1)?.key;
  const [lastWidth, setLastWidth] = useState(lastMin);
  useLayoutEffect(() => {
    const cells = frame.current?.querySelectorAll(
      "tbody tr td:last-child ." + styles.cell,
    );
    let natural = lastMin;
    cells?.forEach((cell) => {
      const child = cell.firstElementChild;
      if (child)
        natural = Math.max(
          natural,
          Math.ceil(child.getBoundingClientRect().width) + sizes["--space-8"],
        );
    });
    setLastWidth((previous) => Math.max(previous, natural));
  }, [rows, columns.length, lastKey, lastMin, sizes]);
  // Nothing is cut off: each column is at least as wide as its own heading and its widest
  // visible value, up to the column maximum. Where the minimums do not fit the card the list
  // scrolls sideways, as Odoo's does, rather than cut a value.
  const [heads, setHeads] = useState<Map<string, number>>(new Map());
  useLayoutEffect(() => {
    const measure = () => {
      const next = new Map<string, number>();
      const padding = new Map<string, number>();
      // The text is measured, not the box the column gave it: titles and cells are blocks.
      const grow = (element: HTMLElement | null, owner: HTMLElement | null) => {
        const key = owner?.dataset.column;
        if (!element || !owner || !key) return;
        if (!padding.has(key)) {
          const style = getComputedStyle(owner);
          padding.set(
            key,
            parseFloat(style.paddingInlineStart) +
              parseFloat(style.paddingInlineEnd),
          );
        }
        const text = document.createRange();
        text.selectNodeContents(element);
        // jsdom ranges have no layout; there the column keeps its stylesheet width.
        if (typeof text.getBoundingClientRect !== "function") return;
        next.set(
          key,
          Math.max(
            next.get(key) ?? 0,
            Math.ceil(text.getBoundingClientRect().width + padding.get(key)!),
          ),
        );
      };
      frame.current
        ?.querySelectorAll<HTMLElement>("thead th")
        .forEach((th) =>
          grow(th.querySelector<HTMLElement>("." + styles.columnTitle), th),
        );
      frame.current
        ?.querySelectorAll<HTMLElement>("tbody td[data-column]")
        .forEach((td) =>
          grow(td.querySelector<HTMLElement>("." + styles.cell), td),
        );
      setHeads((previous) =>
        previous.size === next.size &&
        [...next].every(([key, width]) => previous.get(key) === width)
          ? previous
          : next,
      );
    };
    measure();
  }, [columns, rows]);
  // The first paint is already the final layout: the columns share the card's width by weight
  // here, before paint, and again whenever that width changes (a scrollbar appears, the window
  // resizes), until the person drags a column edge. Each column keeps its own minimum and
  // maximum, and the last one takes what is left, so the table always fills the card.
  const manual = useRef(false);
  const fit = () => {
    const fixed =
      sizes["--space-12"] * ((selection ? 1 : 0) + (columnControl ? 1 : 0));
    const available = (frame.current?.clientWidth ?? 0) - fixed;
    if (available <= 0 || !columns.length) return;
    const last = columns.length - 1;
    const bounds = columns.map((col, index) => {
      const max = index === last ? Infinity : sizes["--column-max"];
      const base =
        index === last
          ? lastWidth
          : col.widget === "status"
            ? sizes["--column-status-min"]
            : sizes["--column-min"];
      return {
        min: Math.min(max, Math.max(base, heads.get(col.key) ?? 0)),
        max,
      };
    });
    const result = columns.map(() => 0);
    let open = columns.map((_, index) => index);
    let room = available;
    // The browser's own flex rule: share by weight, freeze what hits a bound, share the rest.
    while (open.length) {
      const total = open.reduce((sum, i) => sum + weight(columns[i]), 0);
      const clamped = open.filter((i) => {
        const share = (room * weight(columns[i])) / total;
        return share < bounds[i].min || share > bounds[i].max;
      });
      if (!clamped.length) {
        open.forEach(
          (i) => (result[i] = Math.floor((room * weight(columns[i])) / total)),
        );
        break;
      }
      clamped.forEach((i) => {
        const share = (room * weight(columns[i])) / total;
        result[i] = Math.min(bounds[i].max, Math.max(bounds[i].min, share));
        room -= result[i];
      });
      open = open.filter((i) => !clamped.includes(i));
    }
    // Rounding leaves the last column the remainder, so the edge is exact.
    const rest = result
      .slice(0, last)
      .reduce((sum, w) => sum + Math.round(w), 0);
    const next = new Map(
      columns.map((col, i) => [
        col.key,
        i === last
          ? Math.max(lastWidth, available - rest)
          : Math.round(result[i]),
      ]),
    );
    setWidths((previous) =>
      previous.size === next.size &&
      [...next].every(([key, width]) => previous.get(key) === width)
        ? previous
        : next,
    );
  };
  const refit = useRef(fit);
  refit.current = fit;
  const shape = `${columns.map((col) => col.key)}|${selection ? 1 : 0}${columnControl ? 1 : 0}|${lastWidth}|${[...heads.values()]}`;
  useLayoutEffect(() => {
    const element = frame.current;
    if (!element || manual.current) return;
    refit.current();
    const watch = new ResizeObserver(() => {
      if (!manual.current) refit.current();
    });
    watch.observe(element);
    return () => watch.disconnect();
  }, [shape]);
  const key = (row: RecordData) => String(row.id);
  const blocked = (row: RecordData) =>
    selection ? row.actions?.[selection.action]?.allowed === false : false;
  function select(keys: "all" | Set<React.Key>) {
    if (!selection) return;
    const here = new Set(rows.map(key));
    const next = new Map([...selection.rows].filter(([id]) => !here.has(id)));
    for (const row of rows)
      if (!blocked(row) && (keys === "all" || keys.has(key(row))))
        next.set(key(row), row);
    selection.set(next);
  }
  const minimum = columns.reduce(
    (sum, col, index) =>
      sum +
      (index === columns.length - 1
        ? Math.max(lastWidth, widths.get(col.key) ?? 0)
        : (widths.get(col.key) ?? sizes["--column-initial"])),
    0,
  );
  const hasControl = Boolean(columnControl);
  // The rows are built once per data, so the second render that sets the column widths reuses
  // them instead of building every cell again.
  const rowElements = useMemo(
    () =>
      rows.map((row) => (
        <Row
          key={row.id}
          id={String(row.id)}
          textValue={text(row[labelField])}
          onHoverStart={() => prefetch(row)}
        >
          {selection && (
            <Cell>
              <Checkbox slot="selection" className={styles.selectBox}>
                <span className={styles.checkbox} aria-hidden="true" />
              </Checkbox>
            </Cell>
          )}
          {columns.map((col) => (
            <Cell
              key={col.key}
              data-column={col.key}
              data-phone-priority={col.phone_priority ?? 1}
              data-empty={blank(row[col.field ?? ""]) || undefined}
            >
              <div
                className={`${styles.cell}${col.widget === "number" ? ` ${styles.number}` : ""}`}
              >
                <span className="phone-label">{col.label}</span>
                {col.field === labelField &&
                (!col.widget || col.widget === "text") ? (
                  <Link
                    to={
                      (routeField
                        ? text(row[routeField])
                        : `${route}/${row.id}`
                      ).split("?")[0]
                    }
                    search={() =>
                      Object.fromEntries(
                        new URLSearchParams(
                          (routeField ? text(row[routeField]) : "").split(
                            "?",
                          )[1] ?? "",
                        ),
                      )
                    }
                    onFocus={() => prefetch(row)}
                    onClick={(event) => {
                      if (
                        event.button === 0 &&
                        !event.ctrlKey &&
                        !event.metaKey &&
                        !event.shiftKey
                      ) {
                        event.preventDefault();
                        event.stopPropagation();
                        open(row, event.detail !== 0);
                      }
                    }}
                  >
                    {recordName(row, col.field ?? "", col.context)}
                  </Link>
                ) : (
                  <FieldValue node={col} record={row} />
                )}
              </div>
            </Cell>
          ))}
          {hasControl && <Cell />}
        </Row>
      )),
    [
      rows,
      columns,
      labelField,
      route,
      routeField,
      selection,
      prefetch,
      open,
      hasControl,
    ],
  );
  return (
    <div
      ref={frame}
      role="region"
      tabIndex={0}
      aria-label={node.label}
      aria-describedby={describedBy}
      className={`${styles.frame} ${layout.stacked}`}
      onPointerDownCapture={() => {
        pointer.current = true;
      }}
      onKeyDownCapture={() => {
        pointer.current = false;
      }}
    >
      {columnControl && (
        <div className={styles.tableOptions}>{columnControl}</div>
      )}
      <ResizableTableContainer
        aria-label={node.label}
        onResizeStart={() => {
          manual.current = true;
        }}
        onResize={(sizes) =>
          setWidths(
            new Map(
              [...sizes].map(([key, value]) => [String(key), Number(value)]),
            ),
          )
        }
      >
        <Table
          aria-label={node.label}
          className={styles.table}
          selectionMode={selection ? "multiple" : "none"}
          disabledBehavior="selection"
          disabledKeys={rows.filter(blocked).map(key)}
          selectedKeys={
            new Set(
              rows.filter((row) => selection?.rows.has(key(row))).map(key),
            )
          }
          onSelectionChange={select}
          style={{
            minInlineSize: widths.size ? minimum : undefined,
          }}
          sortDescriptor={
            ordering
              ? {
                  column:
                    columns.find(
                      (col) => col.ordering === ordering.replace(/^-/, ""),
                    )?.key ?? "",
                  direction: ordering.startsWith("-")
                    ? "descending"
                    : "ascending",
                }
              : undefined
          }
          onSortChange={(descriptor) => {
            const col = columns.find((item) => item.key === descriptor.column);
            if (col?.ordering)
              sort(
                (descriptor.direction === "descending" ? "-" : "") +
                  col.ordering,
              );
          }}
          onRowAction={(key) => {
            const row = rows.find((item) => String(item.id) === String(key));
            if (row) open(row, pointer.current);
          }}
        >
          <TableHeader>
            {selection && (
              <Column
                id="select"
                textValue="Select"
                width={sizes["--space-12"]}
                minWidth={sizes["--space-12"]}
                maxWidth={sizes["--space-12"]}
              >
                <Checkbox slot="selection" className={styles.selectBox}>
                  <span className={styles.checkbox} aria-hidden="true" />
                </Checkbox>
              </Column>
            )}
            {columns.map((col, index) => (
              <Column
                key={col.key}
                id={col.key}
                isRowHeader={index === 0}
                data-number={col.widget === "number" || undefined}
                data-column={col.key}
                allowsSorting={Boolean(col.ordering)}
                width={
                  widths.size
                    ? index === columns.length - 1
                      ? Math.max(lastWidth, widths.get(col.key) ?? 0)
                      : widths.get(col.key)
                    : `${weight(col)}fr`
                }
                minWidth={
                  widths.size && index === columns.length - 1
                    ? lastWidth
                    : col.widget === "status"
                      ? sizes["--column-status-min"]
                      : sizes["--column-min"]
                }
                maxWidth={
                  index === columns.length - 1
                    ? undefined
                    : sizes["--column-max"]
                }
                textValue={col.label}
              >
                {({ sortDirection }) => (
                  <>
                    <span className={styles.columnTitle}>
                      {col.label}
                      {sortDirection && (
                        <span aria-hidden="true">
                          <Icon name={sortDirection} />
                        </span>
                      )}
                    </span>
                    {index !== columns.length - 1 && (
                      <ColumnResizer
                        className={styles.resizer}
                        aria-label={`Resize ${col.label} column`}
                      />
                    )}
                  </>
                )}
              </Column>
            ))}
            {columnControl && (
              <Column
                id="column-options"
                textValue="Optional columns"
                width={sizes["--space-12"]}
                minWidth={sizes["--space-12"]}
                maxWidth={sizes["--space-12"]}
              >
                <span className={styles.sr}>Optional columns</span>
              </Column>
            )}
          </TableHeader>
          <TableBody
            renderEmptyState={() => (
              <EmptyState match={filtered}>
                {filtered
                  ? `No ${node.label.toLowerCase()} match these filters.`
                  : `No ${node.label.toLowerCase()} yet.`}
              </EmptyState>
            )}
          >
            {rowElements}
          </TableBody>
        </Table>
      </ResizableTableContainer>
    </div>
  );
}
