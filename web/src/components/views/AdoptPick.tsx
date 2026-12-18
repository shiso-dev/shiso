import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Checkbox } from "react-aria-components";
import { readJSON } from "../../api/client";
import { useServices } from "../../lib/services";
import type { ListPage, RecordData } from "../../lib/view-types";
import { text } from "./Fields";
import { FieldHelp } from "../ui/FieldHelp";
import styles from "./Views.module.css";
import { modelRoute } from "../../api/model-path";

const PAGE = 25;

/** The first step of "Add existing environment" (decision 0128): the found databases the person
 * may see, searchable by name and by server. The list is the Discovery list's own endpoint, so
 * it is trimmed exactly as that list is. */
export function PickStep({
  picked,
  toggle,
  error,
}: {
  picked: Map<number, RecordData>;
  toggle: (row: RecordData) => void;
  error?: string[];
}) {
  const services = useServices();
  const [search, setSearch] = useState("");
  const query = search.trim();
  const found = useQuery({
    queryKey: ["adoption-candidates", query],
    queryFn: () =>
      readJSON<ListPage>(
        `${modelRoute("discovery.candidate")}?${new URLSearchParams({ kind: "database", ordering: "name", page_size: String(PAGE), ...(query ? { search: query } : {}) })}`,
      ),
    retry: false,
    gcTime: 0,
  });
  const rows = (found.data?.results ?? []).filter(
    (row) => row.actions?.adopt?.allowed,
  );
  const discovery = services.navigation.apps
    .flatMap((app) => app.items)
    .some((item) => item.route === "/discovery");
  const nothing = found.isSuccess && !query && found.data.count === 0;
  return (
    <>
      <p>Choose the found databases that make up the environment.</p>
      <div className={styles.fieldInput}>
        <input
          type="search"
          aria-label="Search found databases"
          placeholder="Search by name or server"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
      </div>
      {error && (
        <FieldHelp tone="error" role="alert">
          {error.join(" ")}
        </FieldHelp>
      )}
      {found.isPending && <p role="status">Looking for found databases…</p>}
      {found.isError && (
        <p role="alert" className={styles.notice}>
          Could not load the found databases. Try again.
        </p>
      )}
      {nothing && (
        <p>
          No found database is waiting for adoption.
          {discovery && (
            <>
              {" "}
              Scan a server in <Link to="/discovery">Servers › Discovery</Link>.
            </>
          )}
        </p>
      )}
      {found.isSuccess && !nothing && rows.length === 0 && (
        <p>No found database matches this search.</p>
      )}
      <ul className={styles.stepList}>
        {rows.map((row) => (
          <li key={String(row.id)}>
            <Checkbox
              className={styles.choiceItem}
              isSelected={picked.has(Number(row.id))}
              onChange={() => toggle(row)}
            >
              <span className={styles.checkbox} aria-hidden="true" />
              <strong>{text(row.name)}</strong>
              {row.host_name ? (
                <span className={styles.muted}> on {text(row.host_name)}</span>
              ) : null}
            </Checkbox>
          </li>
        ))}
      </ul>
      {found.isSuccess && found.data.count > PAGE && (
        <p className={styles.muted}>
          Showing the first {PAGE} of {found.data.count}. Search to narrow them.
        </p>
      )}
    </>
  );
}
