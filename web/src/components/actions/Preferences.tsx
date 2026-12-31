import {
  queryOptions,
  useQuery,
  type QueryClient,
} from "@tanstack/react-query";
import type { ComponentType } from "react";
import { registry } from "../../lib/registry";
import { useServices, type Services } from "../../lib/services";
import { entriesQuery, preferencesQuery } from "../../lib/interface-state";
import type { ThemeChoice } from "../../lib/theme";
import { useSavePreferences } from "../../lib/use-save-preferences";
import { FieldHelp } from "../ui/FieldHelp";
import { Select } from "../ui/Select";
import { RequestState } from "../views/RequestState";
import styles from "../views/Views.module.css";
import { FieldGroup, FieldRow } from "../views/FieldInput";
import { HashTabs, useHashTabs } from "../views/HashTabs";
import { sessionsQuery } from "./OwnSessions";
import PreferencesSecurity from "./PreferencesSecurity";
import { browsersQuery } from "./TwoStep";

/** What a module adds to this page: under the key of its menu, as in `Systray`, so it is there
 * only where the module is installed. Its `query` is read before the page is shown. */
export interface PreferenceSection {
  default: ComponentType;
  query: Parameters<QueryClient["prefetchQuery"]>[0];
}
const sections =
  registry.category<() => Promise<PreferenceSection>>("preferences");

function sectionsQuery(apps: Services["navigation"]["apps"]) {
  const keys = apps.map((app) => app.key).filter((key) => sections.get(key));
  return queryOptions({
    queryKey: ["preference-sections", ...keys],
    queryFn: () => Promise.all(keys.map((key) => sections.get(key)!())),
  });
}

/** The reads the route loader makes before this page replaces the screen. */
export const queries = (
  { navigation }: Pick<Services, "navigation">,
  queryClient: QueryClient,
) => [
  queryClient.prefetchQuery(preferencesQuery),
  queryClient.prefetchQuery(entriesQuery),
  queryClient.prefetchQuery(browsersQuery),
  queryClient.prefetchQuery(sessionsQuery),
  // a prefetch, as its neighbours: a section that fails to load leaves the page
  queryClient.prefetchQuery(sectionsQuery(navigation.apps)).then(() => {
    const key = sectionsQuery(navigation.apps).queryKey;
    const found = queryClient.getQueryData(key) ?? [];
    return Promise.all(found.map((s) => queryClient.prefetchQuery(s.query)));
  }),
];

const TABS = ["general", "security"];

export default function Preferences() {
  const services = useServices();
  const selected = useHashTabs(TABS, "preferences");
  // The loader asked: a failure is shown, not asked for again on arrival (0175).
  const preferences = useQuery({ ...preferencesQuery, retryOnMount: false });
  const entries = useQuery({ ...entriesQuery, retryOnMount: false });
  const save = useSavePreferences();
  const added = useQuery({
    ...sectionsQuery(services.navigation.apps),
    retryOnMount: false,
  });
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
  const general = (
    <>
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
      {added.error && (
        <RequestState error={added.error} retry={() => void added.refetch()} />
      )}
      {added.data?.map(({ default: Section }, index) => (
        <Section key={index} />
      ))}
    </>
  );
  return (
    // the cards end where the header ends, as beside a side list
    <section data-full-width>
      <HashTabs
        label="Preferences sections"
        selected={selected!}
        tabs={[
          { key: TABS[0], label: "General", content: general },
          {
            key: TABS[1],
            label: "Security",
            content: <PreferencesSecurity />,
          },
        ]}
      />
    </section>
  );
}
