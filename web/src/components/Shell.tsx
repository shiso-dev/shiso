import { endPrefetching, usePrefetch } from "../lib/prefetch";
import { Link, Outlet } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useServices, pollInterval } from "../lib/services";
import {
  OUTSIDE_THE_MENUS,
  SETTINGS_GROUP,
  showsList,
  type Crumb,
} from "../lib/navigation";
import styles from "./Shell.module.css";
import { ConnectionBanner } from "./ConnectionBanner";
import {
  PageLocationProvider,
  usePageLocation,
} from "../lib/use-page-location";
import { LoadingIndicator, useLoading } from "./LoadingIndicator";
import { Toasts } from "./Toasts";
import { GlobalSearch } from "./GlobalSearch";
import { ShortcutSheet, openShortcutSheet } from "./ShortcutSheet";
import { PageFrame } from "./PageFrame";
import { MenuDropdown } from "./MenuDropdown";
import { SettingsSection } from "./SettingsSection";
import { ImageSlot } from "./ui/ImageSlot";
import { ThemeMenu, useThemeItems } from "./ThemeMenu";
import { SessionTimeout } from "./SessionTimeout";
import { Icon } from "./views/Icon";

const initials = (name: string) =>
  name
    .split(/[s._-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0].toUpperCase())
    .join("");

/** The frame follows the screen that is showing, not the address being loaded (decision 0175). */
export function Shell() {
  return (
    <PageLocationProvider>
      <ShellFrame />
    </PageLocationProvider>
  );
}

function ShellFrame() {
  const { startData, navigation, data, queryClient } = useServices();
  const prefetch = usePrefetch();
  const loading = useLoading();
  const location = usePageLocation();
  const logout = useRef<HTMLFormElement>(null);
  const themeItems = useThemeItems("theme");
  const [phone, setPhone] = useState(
    () => window.matchMedia("(max-width: 45rem)").matches,
  );
  useEffect(() => {
    const media = window.matchMedia("(max-width: 45rem)");
    const update = () => setPhone(media.matches);
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  const attention = useQuery({
    queryKey: ["attention-count"],
    queryFn: () =>
      data.read<{ count: number }>("/api/v1/attention?page_size=1", true),
    refetchInterval: () => pollInterval("overview"),
  });
  const items = navigation.apps.flatMap((app) => app.items);
  const primaryApps = navigation.apps.filter(
    (app) => !["more", "account", SETTINGS_GROUP].includes(app.key),
  );
  const primary = primaryApps.flatMap((app) => app.items);
  const more = navigation.apps
    .filter((app) => app.key === "more")
    .flatMap((app) => app.items);
  const account = navigation.apps
    .filter((app) => app.key === "account")
    .flatMap((app) => app.items);
  const tabs = navigation.apps
    .filter((app) => app.key === SETTINGS_GROUP)
    .flatMap((app) => app.items);
  const within = (route: string) =>
    location.pathname === route ||
    (route !== "/" && location.pathname.startsWith(route + "/"));
  // A list that opens inside another item's workspace (Environments in Projects) marks that item.
  const direct = items.find((item) => within(item.route));
  const current =
    direct ?? items.find((item) => item.action.child_routes?.some(within));
  // A list reached through a menu item without a menu item of its own (Clients, Environments):
  // the menu declares its title and trail, so its first frame is the final one.
  const child = current?.action.child_lists?.find(
    (list) => list.route === location.pathname,
  );
  // A record's New is on the control panel's first row: its place is kept from the first frame.
  const recordCreates = items.some(
    (item) =>
      (within(item.route) && item.action.creates) ||
      item.action.child_lists?.some(
        (list) => within(list.route) && list.creates,
      ),
  );
  const defaultTrail: Crumb[] = current
    ? [{ label: current.label, href: current.route }]
    : (OUTSIDE_THE_MENUS[location.pathname] ?? []);
  if (current && child)
    defaultTrail.splice(
      0,
      1,
      ...(child.nested ? [{ label: current.label, href: current.route }] : []),
      { label: child.label, href: child.route },
    );
  // The owner of a child list is known from the menu, so its crumb is there while the page loads
  // and the title does not move when the page's own data arrives (feature 1).
  if (
    current &&
    !child &&
    ((!direct && location.pathname !== current.route) ||
      (location.pathname !== current.route && within(current.route)))
  )
    defaultTrail.push({
      label: location.pathname.endsWith("/new") ? "New" : "Details",
      href: location.href,
    });
  const trail = location.state.breadcrumbs ?? defaultTrail;
  // A menu page's own address is a list: its title, and New's place when its model offers New,
  // are known now, so the first frame is already the final one.
  const listing = child
    ? {
        title: child.label,
        creates: child.creates,
        newLabel: child.creates ? child.create_label : undefined,
        list: true,
      }
    : trail.length === 1 && current && location.pathname === current.route
      ? {
          title: tabs.some((tab) => tab.key === current.key)
            ? "Settings"
            : current.label,
          creates: current.action.creates ?? false,
          newLabel: current.action.creates
            ? current.action.create_label
            : undefined,
          list: showsList(current),
        }
      : undefined;
  const inSettings = Boolean(
    current && tabs.some((tab) => tab.key === current.key) && !child,
  );
  const heading = listing?.title ?? null;
  const menuItems = (entries: typeof items) =>
    entries.map((item) => ({
      key: item.key,
      label: item.label,
      href:
        item.route +
        (Object.keys(item.action.parameters).length
          ? `?${new URLSearchParams(item.action.parameters)}`
          : ""),
      current: current?.key === item.key,
    }));
  const moreItems = menuItems([
    ...(phone
      ? primary.filter((item) => item.action?.tag !== "attention")
      : []),
    ...more,
  ]);
  const link = (item: (typeof items)[number]) => (
    <Link
      key={item.key}
      to={item.route}
      {...prefetch.onPath(item.route)}
      search={() => item.action.parameters}
      className={styles.navLink}
      aria-current={current?.key === item.key ? "page" : undefined}
      state={{
        navigationKind: "menu",
        pointer: false,
        breadcrumbs: [{ label: item.label, href: item.route }],
      }}
    >
      {item.icon && <Icon name={item.icon} />}
      {item.label}
      {item.action?.tag === "attention" &&
        (attention.data ? (
          attention.data.count > 0 && (
            <span className={styles.count}>{attention.data.count}</span>
          )
        ) : (
          <span className={styles.count} data-pending="" aria-hidden="true">
            00
          </span>
        ))}
    </Link>
  );
  return (
    <div className={styles.shell}>
      <a className={styles.skip} href="#main">
        Skip to content
      </a>
      <header className={styles.topbar}>
        <Link
          to="/"
          className={styles.brand}
          state={{ navigationKind: "menu" }}
        >
          <ImageSlot
            className={styles.wordmarkLight}
            src="/shiso-wordmark.svg"
            alt="SHISO"
            width={76}
            height={24}
          />
          <ImageSlot
            className={styles.wordmarkDark}
            src="/shiso-wordmark-white.svg"
            alt="SHISO"
            width={76}
            height={24}
          />
        </Link>
        <nav aria-label="Main menu" className={styles.topMenu}>
          {primaryApps.map((app) => (
            <div
              key={app.key}
              className={
                app.items[0].action?.tag === "attention"
                  ? undefined
                  : styles.desktopOnly
              }
            >
              {app.items.length > 1 ? (
                <MenuDropdown
                  key={location.href}
                  label={app.label}
                  trigger={
                    <>
                      {app.icon && <Icon name={app.icon} />}
                      {app.label}
                      <Icon name="caret" />
                    </>
                  }
                  triggerClass={styles.navLink}
                  items={menuItems(app.items)}
                  current={app.items.some((item) => item.key === current?.key)}
                />
              ) : (
                link(app.items[0])
              )}
            </div>
          ))}
          {(more.length > 0 || phone) && (
            <MenuDropdown
              key={location.href}
              label="More areas"
              trigger="More"
              triggerClass={styles.navLink}
              items={moreItems}
              current={moreItems.some((item) => item.current)}
            />
          )}
        </nav>
        <GlobalSearch />
        <ShortcutSheet />
        {!phone && <ThemeMenu />}
        <MenuDropdown
          key={`account:${location.href}`}
          label="Account menu"
          triggerClass={styles.userButton}
          current={[...account, ...tabs].some(
            (item) => item.key === current?.key,
          )}
          placement="bottom end"
          header={
            <>
              <strong>{startData.user.display_name}</strong>
              <small>{startData.user.role_name}</small>
            </>
          }
          items={[
            ...menuItems(account),
            ...(tabs.length
              ? [
                  {
                    key: "settings",
                    label: "Settings",
                    href: "/settings",
                    current: tabs.some((tab) => tab.key === current?.key),
                  },
                ]
              : []),
            ...(phone ? themeItems : []),
            {
              key: "two-step",
              label: "Two-step sign-in",
              href: "/accounts/2fa/",
            },
            {
              key: "shortcuts",
              label: "Keyboard shortcuts",
              shortcut: "sheet" as const,
              onAction: openShortcutSheet,
            },
            {
              key: "sign-out",
              label: "Sign out",
              separator: true,
              onAction: () => logout.current?.requestSubmit(),
            },
          ]}
          trigger={
            <>
              <span className={styles.userName}>
                {startData.user.display_name}
              </span>
              <span className={styles.avatar} aria-hidden="true">
                {initials(startData.user.display_name)}
              </span>
            </>
          }
        />
        <form
          hidden
          ref={logout}
          method="post"
          action="/accounts/logout/"
          onSubmit={() => endPrefetching(queryClient)}
        >
          <input
            type="hidden"
            name="csrfmiddlewaretoken"
            value={startData.csrf_token}
          />
        </form>
      </header>
      <ConnectionBanner />
      <main id="main" className={styles.content} tabIndex={-1}>
        <PageFrame
          trail={trail}
          heading={heading}
          creates={listing?.creates ?? recordCreates}
          newLabel={listing?.newLabel}
          ghostBar={listing?.list ?? false}
          barRow={!inSettings}
        >
          {/* The page being replaced is what is busy (0175), inside the main landmark. */}
          <div
            className={styles.pageBody}
            aria-busy={loading.busy || undefined}
          >
            <SettingsSection>
              <Outlet />
            </SettingsSection>
          </div>
        </PageFrame>
      </main>
      <LoadingIndicator loading={loading} />
      <SessionTimeout signOut={() => logout.current?.requestSubmit()} />
      <Toasts page={current ? `${current.label} page` : "Page"} />
    </div>
  );
}
