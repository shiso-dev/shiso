import { useEffect, useState, type ReactNode } from "react";
import { useNavigate } from "@tanstack/react-router";
import { Tabs, TabList, Tab, TabPanel } from "react-aria-components";
import { useServices } from "../lib/services";
import { usePageLocation } from "../lib/use-page-location";
import { useOpenAction } from "../lib/open-action";
import { NotFound } from "./NotFound";
import { BarHost, TitleOwned, useFoldedTitle } from "./PageFrame";
import styles from "./SettingsSection.module.css";
import viewStyles from "./views/Views.module.css";
import { SETTINGS_GROUP } from "../lib/navigation";

export function SettingsSection({ children }: { children: ReactNode }) {
  const { navigation } = useServices();
  // The page being shown, so the title does not change before its content (0175).
  const path = usePageLocation().pathname;
  const open = useOpenAction();
  const navigate = useNavigate();
  // Settings' tabs sit under its title, so the section's own list bar goes below them.
  const [listBar, setListBar] = useState<HTMLElement | null>(null);
  const tabs = navigation.apps
    .filter((app) => app.key === SETTINGS_GROUP)
    .flatMap((app) => app.items);
  const first = tabs[0];
  const selected = tabs.find((tab) => tab.route === path);
  // One title for the page, its tab's name, which the tabs' own lists leave alone (0122).
  useFoldedTitle(selected?.label ?? null);
  useEffect(() => {
    if (path === "/settings" && first)
      void navigate({
        to: first.route,
        search: () => first.action.parameters,
        replace: true,
        state: { navigationKind: "menu", pointer: false },
      });
  }, [path, first, navigate]);
  if (path === "/settings") return tabs.length ? null : <NotFound />;
  if (!selected) return children;
  return (
    <TitleOwned.Provider value>
      <section className={styles.settings}>
        <Tabs
          selectedKey={selected.key}
          onSelectionChange={(key) => {
            const tab = tabs.find((entry) => entry.key === key);
            if (tab) open(tab.route);
          }}
        >
          <TabList
            aria-label="Settings"
            className={`${viewStyles.tabs} ${styles.tabs}`}
          >
            {tabs.map((tab) => (
              <Tab key={tab.key} id={tab.key} className={viewStyles.tab}>
                {tab.label}
              </Tab>
            ))}
          </TabList>
          <div ref={setListBar} className={styles.listBar} data-bar-host="" />
          <BarHost.Provider value={listBar}>
            {tabs.map((tab) => (
              <TabPanel key={tab.key} id={tab.key}>
                {children}
              </TabPanel>
            ))}
          </BarHost.Provider>
        </Tabs>
      </section>
    </TitleOwned.Provider>
  );
}
