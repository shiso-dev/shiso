import type { ListPage } from "../../lib/view-types";
import { useEffect, useState } from "react";
import { announce } from "../Toasts";
import { Icon } from "./Icon";
import styles from "./Views.module.css";
import { MAX_PAGE_SIZE } from "../../lib/limits";

export function ListPager({
  page,
  start,
  size,
  step,
  resize,
  hint,
  label = "List pages",
  grouped = false,
}: {
  page?: ListPage;
  start: number;
  size: number;
  step: (link: string, start: number) => void;
  resize?: (size: string) => void;
  hint?: string;
  label?: string;
  grouped?: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const end = page ? Math.min(start + page.results.length, page.count) : size;
  const editableEnd =
    resize &&
    (editing ? (
      <span className={styles.pageEndEditor}>
        <span className={styles.pageEndMirror} aria-hidden="true">
          {draft || "\u200b"}
        </span>
        <input
          autoFocus
          type="number"
          className={styles.pageEnd}
          aria-label="Rows per page"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          min={page ? start + 1 : 1}
          max={page ? start + MAX_PAGE_SIZE : MAX_PAGE_SIZE}
          onBlur={(event) => {
            const value = event.currentTarget.valueAsNumber;
            const next = value - (page ? start : 0);
            if (
              Number.isInteger(next) &&
              next >= 1 &&
              next <= MAX_PAGE_SIZE &&
              value !== end
            )
              resize(String(next));
            setEditing(false);
          }}
          onKeyDown={(event) => {
            if (event.key === "Escape") event.currentTarget.value = String(end);
            if (event.key === "Enter" || event.key === "Escape") {
              event.preventDefault();
              event.currentTarget.blur();
            }
          }}
        />
      </span>
    ) : (
      <button
        type="button"
        className={styles.pageEnd}
        aria-label="Rows per page"
        title={`Edit the last row on this page (up to ${MAX_PAGE_SIZE} rows)`}
        onClick={() => {
          setDraft(String(end));
          setEditing(true);
        }}
      >
        {end}
      </button>
    ));
  const range =
    hint ??
    (page
      ? `${page.count === 0 ? 0 : start + 1}–${Math.min(start + page.results.length, page.count)} of ${page.count}`
      : "");
  const loaded = Boolean(page);
  useEffect(() => {
    if (loaded) announce(`${label}: ${range}`);
  }, [range, label, loaded]);
  // Nothing to page through: no pager, as in Odoo.
  if (!page && !hint) return null;
  return (
    <div className={styles.pager} role="group" aria-label={label}>
      <span className={styles.pageRange} data-page-range>
        {resize && page && !hint ? (
          <>
            <span data-page-start>{page.count === 0 ? 0 : start + 1}–</span>
            <span data-page-end>{editableEnd}</span>
            <span data-page-total>
              {" of "}
              {page.count}
            </span>
          </>
        ) : (
          <>
            {range}
            {resize && <> · {editableEnd} per page</>}
          </>
        )}
      </span>
      <span className={styles.pagerArrows}>
        <button
          className={styles.iconButton}
          aria-label={grouped ? "Previous list page" : "Previous page"}
          aria-disabled={!page?.previous}
          onClick={() =>
            page?.previous && step(page.previous, Math.max(0, start - size))
          }
        >
          <Icon name="previous" />
        </button>
        <button
          className={styles.iconButton}
          aria-label={grouped ? "Next list page" : "Next page"}
          aria-disabled={!page?.next}
          onClick={() => page?.next && step(page.next, start + size)}
        >
          <Icon name="next" />
        </button>
      </span>
    </div>
  );
}
