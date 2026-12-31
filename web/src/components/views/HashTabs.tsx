import { useState, type ReactNode } from "react";
import { Tab, TabList, TabPanel, Tabs } from "react-aria-components";
import { useNavigate } from "@tanstack/react-router";
import { usePageLocation } from "../../lib/use-page-location";
import { KeptHeight } from "./KeptHeight";
import styles from "./Views.module.css";

/** The tab that is open: the one the address names, else the one opened before on the same
 * `owner`, else the first. The open tab stays open while the page does, also when another one
 * comes before it. */
export function useHashTabs(keys: string[], owner: unknown) {
  const { hash } = usePageLocation();
  const asked = new URLSearchParams(hash.replace(/^#/, "")).get("tab");
  const [opened, setOpened] = useState({ owner, tab: "" });
  const selected = [
    asked,
    opened.owner === owner ? opened.tab : "",
    keys[0],
  ].find((key) => keys.some((each) => each === key));
  if (selected && (selected !== opened.tab || owner !== opened.owner))
    setOpened({ owner, tab: selected });
  return selected;
}

/** Opens a tab of the page: it stands in the address, which this replaces, so that it adds no
 * step to Back. */
export function useOpenTab() {
  const location = usePageLocation();
  const navigate = useNavigate();
  return (key: string) =>
    void navigate({
      to: location.pathname,
      // keep the query: in a workspace it names the chosen child
      search: true,
      hash: `tab=${key}`,
      replace: true,
      state: (previous) => ({ ...previous, navigationKind: "context" }),
    });
}

/** The one way to draw the tabs of a page. */
export function HashTabs({
  label,
  selected,
  tabs,
}: {
  label: string;
  selected: string;
  tabs: { key: string; label: string; content: ReactNode }[];
}) {
  const openTab = useOpenTab();
  return (
    <KeptHeight>
      <Tabs
        selectedKey={selected}
        onSelectionChange={(key) => openTab(String(key))}
      >
        <TabList aria-label={label} className={styles.tabs}>
          {tabs.map((tab) => (
            <Tab key={tab.key} id={tab.key} className={styles.tab}>
              {tab.label}
            </Tab>
          ))}
        </TabList>
        {tabs.map((tab) => (
          <TabPanel key={tab.key} id={tab.key}>
            {tab.content}
          </TabPanel>
        ))}
      </Tabs>
    </KeptHeight>
  );
}
