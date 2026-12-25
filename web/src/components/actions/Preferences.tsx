import { useQuery, type QueryClient } from "@tanstack/react-query";
import { useServices } from "../../lib/services";
import { entriesQuery, preferencesQuery } from "../../lib/interface-state";
import type { ThemeChoice } from "../../lib/theme";
import { useSavePreferences } from "../../lib/use-save-preferences";
import { FieldHelp } from "../ui/FieldHelp";
import { Select } from "../ui/Select";
import { RequestState } from "../views/RequestState";
import styles from "../views/Views.module.css";
import { FieldGroup, FieldRow } from "../views/FieldInput";
import TwoStep, { browsersQuery } from "./TwoStep";

/** The reads the route loader makes before this page replaces the screen. */
export const queries = (_: unknown, queryClient: QueryClient) => [
  queryClient.prefetchQuery(preferencesQuery),
  queryClient.prefetchQuery(entriesQuery),
  queryClient.prefetchQuery(browsersQuery),
];

export default function Preferences() {
  const services = useServices();
  // The loader asked: a failure is shown, not asked for again on arrival (0175).
  const preferences = useQuery({ ...preferencesQuery, retryOnMount: false });
  const entries = useQuery({ ...entriesQuery, retryOnMount: false });
  const save = useSavePreferences();
  const projects =
    entries.data?.results.filter(
      (entry) => entry.pinned && entry.kind === "project",
    ) ?? [];
  const startOptions = [
    { value: "attention", label: "Attention" },
    ...(services.navigation.apps.some((app) =>
      app.items.some((item) => item.route === "/projects"),
    )
      ? [{ value: "projects", label: "Projects" }]
      : []),
    ...projects.map((entry) => ({
      value: `project:${entry.object_id}`,
      label: entry.label,
    })),
  ];
  return (
    <section>
      <div className={styles.sheet}>
        {!preferences.data ? (
          <RequestState
            error={preferences.error}
            retry={() => void preferences.refetch()}
          />
        ) : (
          <section>
            <div className={styles.groups} data-grid>
              <div className={styles.column}>
                <FieldGroup>
                  <FieldRow label="Start page" htmlFor="start-page">
                    <Select
                      id="start-page"
                      describedBy="start-page-hint"
                      label="Start page"
                      value={
                        preferences.data.start_page === "project"
                          ? `project:${preferences.data.start_project}`
                          : preferences.data.start_page
                      }
                      options={startOptions}
                      onChange={(value) =>
                        void save(
                          value.startsWith("project:")
                            ? {
                                start_page: "project",
                                start_project: Number(value.slice(8)),
                              }
                            : {
                                start_page: value as "attention" | "projects",
                                start_project: null,
                              },
                        )
                      }
                    />
                    <FieldHelp id="start-page-hint">
                      Pin a project in search to make it your start page.
                    </FieldHelp>
                  </FieldRow>
                </FieldGroup>
              </div>
              <div className={styles.column}>
                <FieldGroup>
                  <FieldRow label="Appearance" htmlFor="theme">
                    <Select
                      id="theme"
                      label="Appearance"
                      value={preferences.data.theme}
                      options={[
                        { value: "system", label: "System" },
                        { value: "light", label: "Light" },
                        { value: "dark", label: "Dark" },
                      ]}
                      onChange={(value) =>
                        void save({ theme: value as ThemeChoice })
                      }
                    />
                  </FieldRow>
                </FieldGroup>
              </div>
            </div>
          </section>
        )}
      </div>
      <TwoStep />
    </section>
  );
}
