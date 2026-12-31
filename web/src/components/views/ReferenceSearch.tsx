import { useEffect, useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useServices } from "../../lib/services";
import { listQuery, viewsQuery } from "../../lib/view-data";
import { PICKER_DEBOUNCE_MS } from "../../lib/limits";
import { DialogBody, DialogHeader, DialogShell } from "./DialogFrame";
import { Icon } from "./Icon";
import type { RecordData } from "../../lib/view-types";
import { ListPager } from "./ListPager";
import { ListView } from "./ListView";
import { failedBefore, RequestState } from "./RequestState";
import { rowName } from "./ReferencePicker";
import styles from "./Views.module.css";

const SIZE = 25;
const nothing = () => {};
const first = (only: string, search: string, order: string) =>
  `?${new URLSearchParams([
    ...new URLSearchParams(only),
    ...(search ? [["search", search]] : []),
    ["ordering", order],
    ["page_size", String(SIZE)],
  ])}`;

/** A value that is a list of links keeps only its names: a click on it chooses the row too. */
const plain = (row: RecordData): RecordData => ({
  ...row,
  ...Object.fromEntries(
    Object.entries(row)
      .filter(([, value]) => Array.isArray(value))
      .map(([key, value]) => [
        key,
        (value as { name?: unknown }[]).map((item) =>
          item?.name ? { name: item.name } : item,
        ),
      ]),
  ),
});

/** "Search more…" of a record picker, as in Odoo: the model's own list in a dialog, where a click
 * on a row chooses it. */
export default function ReferenceSearch({
  label,
  endpoint,
  only,
  words,
  close,
  choose,
}: {
  label: string;
  endpoint: string;
  only?: Record<string, string>;
  words: string;
  close: () => void;
  choose: (row: { id: string; name: string }) => void;
}) {
  const { viewCache } = useServices();
  const model = endpoint.split("/").filter(Boolean).at(-1)!;
  const views = useQuery(viewsQuery(model, viewCache));
  const allowed = new URLSearchParams(only).toString();
  const [typed, setTyped] = useState(words);
  const [ordering, setOrdering] = useState("name");
  const [at, setAt] = useState({
    search: first(allowed, words, "name"),
    start: 0,
  });
  useEffect(() => {
    const timer = window.setTimeout(
      () => setAt({ search: first(allowed, typed.trim(), ordering), start: 0 }),
      PICKER_DEBOUNCE_MS,
    );
    return () => window.clearTimeout(timer);
  }, [allowed, typed, ordering]);
  const page = useQuery({
    ...listQuery(endpoint, at.search),
    placeholderData: keepPreviousData,
  });
  // A click anywhere on a row chooses it, so nothing in a row leads elsewhere.
  const list = views.data?.list && {
    ...views.data.list,
    children: views.data.list.children?.map((column) => ({
      ...column,
      route: undefined,
    })),
  };
  return (
    <DialogShell wide overPanel close={close}>
      <DialogHeader title={`Search: ${label}`} close={close} />
      <DialogBody>
        <div className={styles.pick}>
          <div className={styles.toolbar}>
            <div className={styles.searchBox}>
              <Icon name="search" />
              <input
                type="search"
                autoFocus
                aria-label={`Search ${label.toLowerCase()} choices`}
                placeholder="Search…"
                value={typed}
                onChange={(event) => setTyped(event.target.value)}
              />
            </div>
            <ListPager
              page={page.data}
              start={at.start}
              size={SIZE}
              label="Search pages"
              step={(link, start) =>
                setAt({
                  search: new URL(link, window.location.origin).search,
                  start,
                })
              }
            />
          </div>
          {list && page.data ? (
            <ListView
              node={list}
              nameFirst
              rows={page.data.results.map(plain)}
              route={views.data?.resource?.route ?? ""}
              ordering={ordering}
              sort={setOrdering}
              open={(row) => choose({ id: String(row.id), name: rowName(row) })}
              prefetch={nothing}
              filtered={typed.trim() !== ""}
            />
          ) : (
            <RequestState
              error={views.error ?? page.error}
              asking={failedBefore(views) || failedBefore(page)}
              retry={() => Promise.all([views.refetch(), page.refetch()])}
            />
          )}
        </div>
      </DialogBody>
    </DialogShell>
  );
}
