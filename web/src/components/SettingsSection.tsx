import { useEffect, type ReactNode } from "react";
import { useLocation, useNavigate } from "@tanstack/react-router";
import { Tabs, TabList, Tab, TabPanel } from "react-aria-components";
import { useServices } from "../lib/services";
import { useOpenAction } from "../lib/open-action";
import { NotFound } from "./NotFound";
import { TitleOwned, useFoldedTitle } from "./PageFrame";
import styles from "./SettingsSection.module.css";
import viewStyles from "./views/Views.module.css";
import { SETTINGS_GROUP } from "../lib/navigation";

export function SettingsSection({ children }: { children: ReactNode }) {
  const { navigation } = useServices();
  const path = useLocation({ select: (location) => location.pathname });
  const open = useOpenAction();
  const navigate = useNavigate();
  const tabs = navigation.apps
    .filter((app) => app.key === SETTINGS_GROUP)
    .flatMap((app) => app.items);
  const selected = tabs.find((tab) => tab.route === path);
  // Settings names itself once, in the one-row title; the tabs name the sections (decision 0122).
  useFoldedTitle(selected ? "Settings" : null);
  useEffect(() => {
    if (path === "/settings" && tabs[0])
      void navigate({
        to: tabs[0].route,
        search: () => tabs[0].action.parameters,
        replace: true,
        state: { navigationKind: "menu", pointer: false },
      });
  }, [path]);
  if (path === "/settings")
    return tabs.length ? <p role="status">Opening Settings…</p> : <NotFound />;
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
          {tabs.map((tab) => (
            <TabPanel key={tab.key} id={tab.key}>
              {children}
            </TabPanel>
          ))}
        </Tabs>
      </section>
    </TitleOwned.Provider>
  );
}
