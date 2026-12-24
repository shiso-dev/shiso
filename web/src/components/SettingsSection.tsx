import { useEffect, useState, type ReactNode } from "react";
import { useNavigate } from "@tanstack/react-router";
import {
  RouterProvider,
  Tabs,
  TabList,
  Tab,
  TabPanel,
} from "react-aria-components";
import { useServices } from "../lib/services";
import { usePageLocation } from "../lib/use-page-location";
import { useOpenAction } from "../lib/open-action";
import { openHref } from "../lib/server-path";
import { headed, MenuDropdown } from "./MenuDropdown";
import { NotFound } from "./NotFound";
import { BarHost, TitleOwned, useFoldedTitle } from "./PageFrame";
import { Icon } from "./views/Icon";
import styles from "./SettingsSection.module.css";
import frameStyles from "./Shell.module.css";
import viewStyles from "./views/Views.module.css";
import { SETTINGS_GROUP, showsList } from "../lib/navigation";

/** Scrolls the list, never the page, until the current name is in view. */
function bringIntoList(tab: HTMLElement | null) {
  const list = tab?.parentElement;
  if (!list) return;
  const { offsetTop: top, offsetHeight: height } = tab;
  if (top < list.scrollTop || top + height > list.scrollTop + list.clientHeight)
    list.scrollTop = top - (list.clientHeight - height) / 2;
}

/** Settings' pages by name: a list on the left, as in Odoo, and in a narrow window a button that
 * opens the same names. Both are always there and CSS shows one, so the page beside them is never
 * mounted again and keeps what was typed. */
export function SettingsSection({ children }: { children: ReactNode }) {
  const { navigation } = useServices();
  // The page being shown, so the title does not change before its content (0175).
  const path = usePageLocation().pathname;
  const open = useOpenAction();
  const navigate = useNavigate();
  // The names stand under the page's title, so the page's own list bar goes above the page alone.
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
  const items = tabs.map((tab) => ({
    key: tab.key,
    label: tab.label,
    href: tab.route,
    current: tab === selected,
    // A heading with one visible entry is drawn as that entry, as in the header.
    section:
      tabs.filter((each) => each.section?.key === tab.section?.key).length > 1
        ? tab.section
        : undefined,
  }));
  return (
    <TitleOwned.Provider value>
      <section className={styles.settings}>
        <Tabs
          orientation="vertical"
          keyboardActivation="manual"
          selectedKey={selected.key}
          className={styles.columns}
        >
          <RouterProvider navigate={(href) => openHref(href, open)}>
            <TabList aria-label="Settings" className={styles.list}>
              {headed(items).flatMap(({ section, entries }) =>
                entries.map((entry, index) => (
                  <Tab
                    key={entry.key}
                    id={entry.key}
                    href={entry.href}
                    ref={entry.current ? bringIntoList : undefined}
                    className={styles.tab}
                    aria-describedby={section && `heading-${section.key}`}
                    data-heads={(section && index === 0) || undefined}
                    data-apart={entry.separator || undefined}
                  >
                    {/* Only tabs may stand in a list of tabs: the heading is drawn above the first
                        of its names, and read as the description of each. */}
                    {section && index === 0 && (
                      <span
                        id={`heading-${section.key}`}
                        className={styles.heading}
                        aria-hidden="true"
                      >
                        {section.label}
                      </span>
                    )}
                    <Icon
                      name={
                        tabs.find((each) => each.key === entry.key)?.icon ??
                        "package"
                      }
                    />
                    <span className={styles.name} title={entry.label}>
                      {entry.label}
                    </span>
                  </Tab>
                )),
              )}
            </TabList>
          </RouterProvider>
          <div className={styles.page}>
            <div className={styles.narrow}>
              <MenuDropdown
                label="Settings pages"
                trigger={
                  <>
                    Settings pages
                    <Icon name="caret" />
                  </>
                }
                triggerClass={viewStyles.button}
                items={items}
              />
            </div>
            {showsList(selected) && (
              <div
                ref={setListBar}
                className={`${styles.listBar} ${frameStyles.panelBar}`}
                data-bar-host=""
                data-ghost=""
              />
            )}
            <BarHost.Provider value={listBar}>
              {tabs.map((tab) => (
                <TabPanel key={tab.key} id={tab.key}>
                  {children}
                </TabPanel>
              ))}
            </BarHost.Provider>
          </div>
        </Tabs>
      </section>
    </TitleOwned.Provider>
  );
}
