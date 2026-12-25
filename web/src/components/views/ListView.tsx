import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { HelpTip } from "../ui/Tooltip";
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

/** Give the cell at or under `target` its whole text as a title, only while it is cut. */
function showCut(target: EventTarget) {
  const element = target as Element;
  const cell =
    element.closest(`.${styles.cell}`) ??
    element.closest("td")?.querySelector(`.${styles.cell}`);
  if (!(cell instanceof HTMLElement)) return;
  const cut = [cell, ...cell.querySelectorAll<HTMLElement>("*")].some(
    (part) => part.scrollWidth > part.clientWidth,
  );
  if (!cut) return cell.removeAttribute("title");
  cell.title = [...cell.childNodes]
    .filter((part) => !(part as Element).classList?.contains("phone-label"))
    .map((part) => part.textContent)
    .join("");
}

/** A link in a row opens its own target, not the row as well: the press stays with the link. */
function keepFromRow(event: React.SyntheticEvent) {
  const { key } = event as React.KeyboardEvent;
  // of the keys only Enter opens: the arrows stay the grid's
  if (key && key !== "Enter") return;
  if ((event.target as Element).closest("a")) event.stopPropagation();
}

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
  routeField = node.route_field,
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
  // A status and a last check keep room for their words.
  const minWidth = (col: ViewNode) =>
    col.widget === "status" || col.widget === "observed"
      ? sizes["--column-status-min"]
      : sizes["--column-min"];
  const [widths, setWidths] = useState<Map<string, number>>(new Map());
  const pointer = useRef(false);
  const frame = useRef<HTMLDivElement>(null);
  // A last column of numbers needs no room for text: it keeps the initial column width.
  const lastMin =
    columns.at(-1)?.widget === "number"
      ? sizes["--column-initial"]
      : sizes["--column-last-min"];
  // Each column wants to be as wide as its own heading and its widest visible value, up to the
  // column maximum; the heading is the width it never goes below.
  const [natural, setNatural] = useState<Map<string, [number, number]>>(
    new Map(),
  );
  useLayoutEffect(() => {
    const element = frame.current;
    if (!element) return;
    const next = new Map<string, [number, number]>();
    const padding = new Map<string, number>();
    // The text is measured, not the box the column gave it: titles and cells are blocks.
    const grow = (
      content: HTMLElement | null,
      owner: HTMLElement,
      part: 0 | 1,
    ) => {
      const key = owner.dataset.column;
      if (!content || !key) return;
      if (!padding.has(key)) {
        const style = getComputedStyle(owner);
        padding.set(
          key,
          parseFloat(style.paddingInlineStart) +
            parseFloat(style.paddingInlineEnd),
        );
      }
      const text = document.createRange();
      text.selectNodeContents(content);
      // jsdom ranges have no layout; there the column keeps its stylesheet width.
      if (typeof text.getBoundingClientRect !== "function") return;
      const widths = next.get(key) ?? [0, 0];
      widths[part] = Math.max(
        widths[part],
        Math.ceil(text.getBoundingClientRect().width + padding.get(key)!),
      );
      next.set(key, widths);
    };
    // A value already cut with "..." is measured at its full width.
    element.dataset.measuring = "";
    element
      .querySelectorAll<HTMLElement>("thead th[data-column]")
      .forEach((th) => grow(th.querySelector("." + styles.columnTitle), th, 0));
    element
      .querySelectorAll<HTMLElement>("tbody td[data-column]")
      .forEach((td) => grow(td.querySelector("." + styles.cell), td, 1));
    delete element.dataset.measuring;
    setNatural((previous) =>
      previous.size === next.size &&
      [...next].every(
        ([key, [title, value]]) =>
          previous.get(key)?.[0] === title && previous.get(key)?.[1] === value,
      )
        ? previous
        : next,
    );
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
    const wanted = columns.map((col, index) => {
      const max = index === last ? Infinity : sizes["--column-max"];
      const base = minWidth(col);
      const [title, value] = natural.get(col.key) ?? [0, 0];
      const hard = Math.min(max, Math.max(base, title));
      const want = Math.max(
        hard,
        index === last ? lastMin : 0,
        Math.min(sizes["--column-max"], value),
      );
      return { hard, want, max, value };
    });
    // Short of room, the last column first gives up its spare width.
    if (wanted.reduce((sum, w) => sum + w.want, 0) > available)
      wanted[last].want = Math.max(
        wanted[last].hard,
        Math.min(sizes["--column-max"], wanted[last].value),
      );
    // Where the wanted widths do not fit the card, the widest give way first and their values
    // end in "..."; the list scrolls sideways only when the headings themselves do not fit.
    let cap = Math.max(...wanted.map((w) => w.want));
    const at = (limit: number) =>
      wanted.map((w) => Math.max(w.hard, Math.min(w.want, limit)));
    const total = (widths: number[]) => widths.reduce((a, b) => a + b, 0);
    if (total(at(cap)) > available) {
      let low = 0;
      while (cap - low > 1) {
        const middle = (low + cap) / 2;
        if (total(at(middle)) > available) cap = middle;
        else low = middle;
      }
      cap = low;
    }
    const bounds = at(cap).map((min, index) => ({
      min: Math.floor(min),
      max: wanted[index].max,
    }));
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
          ? Math.max(bounds[last].min, available - rest)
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
  const shape = `${columns.map((col) => col.key)}|${selection ? 1 : 0}${columnControl ? 1 : 0}|${lastMin}|${[...natural.values()]}`;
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
      (widths.get(col.key) ??
        (index === columns.length - 1 ? lastMin : sizes["--column-initial"])),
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
                onPointerDown={keepFromRow}
                onMouseDown={keepFromRow}
                onKeyDown={keepFromRow}
                onClick={keepFromRow}
              >
                <span className="phone-label">
                  {col.label}
                  {/* a phone has no row of heads: the help stands beside the word */}
                  {col.help && <HelpTip text={col.help} label={col.label} />}
                </span>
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
      // A value cut with "..." shows all of itself on hover or focus.
      onPointerOver={(event) => showCut(event.target)}
      onFocus={(event) => showCut(event.target)}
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
                width={widths.size ? widths.get(col.key) : `${weight(col)}fr`}
                minWidth={minWidth(col)}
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
                      {col.help && (
                        <HelpTip text={col.help} label={col.label} />
                      )}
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
            renderEmptyState={() => <EmptyState match={filtered} list={node} />}
          >
            {rowElements}
          </TableBody>
        </Table>
      </ResizableTableContainer>
    </div>
  );
}
