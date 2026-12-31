import { reportError } from "../../lib/error-routing";
import { useId, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { readJSON, writeJSON, WriteError } from "../../api/client";
import { useServices } from "../../lib/services";
import { notify } from "../Toasts";
import { undoable } from "../../lib/undo";
import { commitUndos } from "../../lib/notifications";
import { formErrors } from "../../lib/form-errors";
import { FieldHelp } from "../ui/FieldHelp";
import { ListPager } from "./ListPager";
import { failedBefore, RequestState } from "./RequestState";
import styles from "./Views.module.css";
import { MAX_FILTER_NAME } from "../../lib/limits";
interface Saved {
  id: number;
  name: string;
  shared: boolean;
  can_edit: boolean;
  presets: string[];
  domain: unknown[];
  search: string;
  search_field: string;
  ordering: string;
  group_by: string;
  notice: string;
}
// A deleted favourite is sent when its undo ends; only then is its name free again.
const removals = new Set<Promise<boolean>>();
export default function SavedFilters({
  model,
  params,
  shared,
  apply,
}: {
  model: string;
  params: URLSearchParams;
  shared: boolean;
  apply: (values: Record<string, string | undefined>, notice: string) => void;
}) {
  const { startData, queryClient } = useServices();
  const id = useId();
  const [name, setName] = useState("");
  const [editing, setEditing] = useState<Saved>();
  const [saving, setSaving] = useState(false);
  const [share, setShare] = useState(false);
  const [pending, setPending] = useState(false);
  const [address, setAddress] = useState("");
  const [refused, setRefused] = useState("");
  const [start, setStart] = useState(0);
  const page = useQuery({
    queryKey: ["saved-filters", model, address],
    queryFn: () =>
      readJSON<{
        count: number;
        next: string | null;
        previous: string | null;
        results: Saved[];
      }>(
        address ||
          `/api/v1/models/accounts.savedfilter/?model=${encodeURIComponent(model)}`,
      ),
  });
  // Deleting a favorite needs no confirmation: it goes at once and the request waits for the
  // undo toast to end (lib/undo.ts).
  async function remove(item: Saved) {
    const key = ["saved-filters", model, address];
    // its button goes now: the keyboard goes back to the search box
    document.getElementById("list-search")?.focus();
    const removal = undoable<{ count: number; results: Saved[] }, unknown>(
      queryClient,
      key,
      {
        message: `Favourite ${item.name} removed.`,
        apply: (current) => ({
          ...current,
          count: current.count - 1,
          results: current.results.filter((entry) => entry.id !== item.id),
        }),
        send: () =>
          writeJSON(
            `/api/v1/models/accounts.savedfilter/${item.id}`,
            "DELETE",
            startData.csrf_token,
          ),
      },
    );
    removals.add(removal);
    const sent = await removal;
    removals.delete(removal);
    if (sent)
      await queryClient.invalidateQueries({
        queryKey: ["saved-filters", model],
      });
    // the undo's own button is gone once pressed
    requestAnimationFrame(() => {
      if (document.activeElement === document.body)
        document.getElementById("list-search")?.focus();
    });
  }
  async function write(method: "POST" | "PATCH", target?: Saved) {
    if (pending) return;
    if (!name.trim()) {
      document.getElementById(id)?.focus();
      return;
    }
    setPending(true);
    setRefused("");
    try {
      if (removals.size) {
        commitUndos();
        await Promise.all(removals);
      }
      await writeJSON(
        `/api/v1/models/accounts.savedfilter/${target ? target.id : ""}`,
        method,
        startData.csrf_token,
        target
          ? { name: name.trim() }
          : {
              name: name.trim(),
              model,
              shared: share,
              presets: (params.get("filter") ?? "").split(",").filter(Boolean),
              domain: JSON.parse(params.get("domain") ?? "[]"),
              search: params.get("search") ?? "",
              search_field: params.get("search_field") ?? "",
              ordering: params.get("ordering") ?? "",
              group_by: params.get("group_by") ?? "",
            },
      );
      setName("");
      setEditing(undefined);
      setSaving(false);
      setAddress("");
      setStart(0);
      await queryClient.invalidateQueries({
        queryKey: ["saved-filters", model],
      });
      requestAnimationFrame(() => {
        if (document.activeElement === document.body)
          document.getElementById(`${id}-save`)?.focus();
      });
      notify(target ? "Favourite renamed." : "Search saved.");
    } catch (error) {
      if (
        reportError(error, { fields: true }) === "fields" &&
        error instanceof WriteError
      ) {
        const { fields, alert } = formErrors(error.detail, new Set(["name"]));
        setRefused([...(fields.name ?? []), ...alert].join(" "));
        document.getElementById(id)?.focus();
      }
    } finally {
      setPending(false);
    }
  }
  return (
    <>
      {page.isPending || page.error ? (
        <RequestState
          error={page.error}
          asking={failedBefore(page)}
          retry={() => page.refetch()}
        />
      ) : (
        <>
          {[false, true].map((sharedGroup) => {
            const items =
              page.data?.results.filter(
                (item) => item.shared === sharedGroup,
              ) ?? [];
            return items.length ? (
              <div key={String(sharedGroup)} className={styles.favoriteGroup}>
                <h3>{sharedGroup ? "Shared" : "Personal"}</h3>
                {items.map((item, index) => (
                  <div key={item.id} className={styles.favorite}>
                    <button
                      data-panel-item
                      tabIndex={index === 0 ? 0 : -1}
                      className={styles.panelItem}
                      onClick={() =>
                        apply(
                          {
                            filter: item.presets.join(",") || undefined,
                            domain: item.domain?.length
                              ? JSON.stringify(item.domain)
                              : undefined,
                            search: item.search || undefined,
                            search_field: item.search_field || undefined,
                            ordering: item.ordering || undefined,
                            group_by: item.group_by || undefined,
                            expanded: undefined,
                            favorite: item.name,
                          },
                          item.notice,
                        )
                      }
                    >
                      {item.name}
                    </button>
                    {item.can_edit && (
                      <div className={styles.favoriteActions}>
                        <button
                          className={styles.textButton}
                          aria-disabled={pending}
                          aria-label={`Rename ${item.name}`}
                          onClick={() => {
                            if (!pending) {
                              setEditing(item);
                              setRefused("");
                              setName(item.name);
                              setSaving(true);
                              requestAnimationFrame(() =>
                                document.getElementById(id)?.focus(),
                              );
                            }
                          }}
                        >
                          Rename
                        </button>
                        <button
                          className={styles.textButton}
                          aria-disabled={pending}
                          aria-label={`Delete ${item.name}`}
                          onClick={() => void remove(item)}
                        >
                          Delete
                        </button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            ) : null;
          })}
          {page.data?.count === 0 && (
            <p className={styles.muted}>No saved searches yet.</p>
          )}
          {page.data && page.data.count > startData.page_size && (
            <ListPager
              size={startData.page_size}
              page={{
                ...page.data,
                results: page.data.results.map((item) => ({ id: item.id })),
              }}
              start={start}
              step={(link, start) => {
                setAddress(link);
                setStart(start);
              }}
            />
          )}
        </>
      )}
      <hr />
      <button
        id={`${id}-save`}
        data-panel-item
        tabIndex={page.data?.count ? -1 : 0}
        className={styles.panelItem}
        onClick={() => {
          setSaving(!saving);
          setRefused("");
          setEditing(undefined);
          setName("");
          // opening: the keyboard is for the name
          requestAnimationFrame(() => document.getElementById(id)?.focus());
        }}
      >
        Save current search
      </button>
      {saving && (
        <form
          className={styles.builder}
          onSubmit={(event) => {
            event.preventDefault();
            void write(editing ? "PATCH" : "POST", editing);
          }}
        >
          <label htmlFor={id}>
            {editing ? "New favourite name" : "Favourite name"}
          </label>
          <input
            id={id}
            className={styles.toolInput}
            value={name}
            onChange={(event) => {
              setName(event.target.value);
              setRefused("");
            }}
            aria-invalid={Boolean(refused) || undefined}
            aria-describedby={refused ? `${id}-error` : undefined}
            maxLength={MAX_FILTER_NAME}
            readOnly={pending}
            required
          />
          {refused && (
            <FieldHelp tone="error" id={`${id}-error`} role="alert">
              {refused}
            </FieldHelp>
          )}
          {!editing && shared && (
            <label className={styles.checkLabel}>
              <input
                type="checkbox"
                checked={share}
                onChange={(event) => setShare(event.target.checked)}
              />
              Share with everyone
            </label>
          )}
          <button
            type="submit"
            className={styles.button}
            aria-disabled={pending}
          >
            {editing ? "Rename" : "Save"}
          </button>
        </form>
      )}
    </>
  );
}
