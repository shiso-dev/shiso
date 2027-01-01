import { signIn } from "../api/client";
import { endPrefetching, usePrefetch } from "../lib/prefetch";
import { shortCount } from "../lib/limits";
import { MINE_HINT } from "../lib/action-words";
import { Link, Outlet, useRouter } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useServices, pollInterval } from "../lib/services";
import {
  ACCOUNT_GROUP,
  appOf,
  appsOf,
  ATTENTION_GROUP,
  forgetApp,
  lastApp,
  OUTSIDE_THE_MENUS,
  rememberApp,
  searchOf,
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
import { headed, MenuDropdown } from "./MenuDropdown";
import { AppMenus, type MenuEntry } from "./AppMenus";
import { useShortcut } from "../lib/shortcuts";
import { SettingsSection } from "./SettingsSection";
import { ImageSlot } from "./ui/ImageSlot";
import { Systray } from "./Systray";
import { ThemeMenu, useThemeItems } from "./ThemeMenu";
import { SessionTimeout } from "./SessionTimeout";
import { Icon } from "./views/Icon";

const initials = (name: string) =>
  name
    .split(/[\s._-]+/)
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
      data.read<{ count: number }>(
        "/api/v1/attention?page_size=1&mine=true",
        true,
      ),
    refetchInterval: () => pollInterval("overview"),
  });
  const items = navigation.apps.flatMap((app) => app.items);
  const account = navigation.apps
    .filter((app) => app.key === ACCOUNT_GROUP)
    .flatMap((app) => app.items);
  const bell = navigation.apps.find((app) => app.key === ATTENTION_GROUP);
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
  // A new record's own page has no New.
  const recordCreates =
    !location.pathname.endsWith("/new") &&
    items.some(
      (item) =>
        (within(item.route) && item.action.creates) ||
        item.action.child_lists?.some(
          (list) => within(list.route) && list.creates,
        ),
    );
  const defaultTrail: Crumb[] = current
    ? [{ label: current.label, href: current.route }]
    : // Those pages are the administrator's; for anyone else nothing there has a name.
      (startData.authority.is_administrator &&
        OUTSIDE_THE_MENUS[location.pathname]) ||
      [];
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
        list: true,
      }
    : trail.length === 1 && current && location.pathname === current.route
      ? {
          title: current.label,
          creates: current.action.creates ?? false,
          list: showsList(current),
        }
      : undefined;
  const heading = listing?.title ?? null;
  // Which app's menus the header shows. The home page is in none; a page of no app, such as
  // Attention right after signing in, shows the first one's.
  const home = location.pathname === "/home";
  const apps = appsOf(navigation.apps);
  const app = home ? undefined : (appOf(trail, apps, lastApp()) ?? apps[0]);
  const appKey = app?.key;
  useEffect(() => {
    if (appKey) rememberApp(appKey);
  }, [appKey]);
  const router = useRouter();
  const previous = home && Boolean(location.state.previous);
  const goBack = () => router.history.back();
  useShortcut("previous", goBack, previous);
  const menuItems = (entries: typeof items) =>
    entries.map((item) => ({
      key: item.key,
      label: item.label,
      href:
        item.route +
        (Object.keys(searchOf(item.action)).length
          ? `?${new URLSearchParams(searchOf(item.action))}`
          : ""),
      current: current?.key === item.key,
      section: item.section,
    }));
  const waiting = attention.data?.count;
  // The exact number, where the badge is cut at two digits.
  const counted = (item: (typeof items)[number]) =>
    item.action?.tag === "attention" && waiting !== undefined
      ? `${item.label}, ${waiting}`
      : undefined;
  const link = (item: (typeof items)[number]) => (
    <Link
      key={item.key}
      to={item.route}
      {...prefetch.onPath(item.route)}
      search={() => ({
        ...searchOf(item.action),
        // the number opens what it counts
        ...(item.action?.tag === "attention" ? { mine: "true" } : {}),
      })}
      className={styles.navLink}
      aria-label={counted(item)}
      title={counted(item) && MINE_HINT}
      aria-current={current?.key === item.key ? "page" : undefined}
      state={{
        navigationKind: "menu",
        pointer: false,
        breadcrumbs: [{ label: item.label, href: item.route }],
      }}
    >
      {item.action?.tag === "attention" && item.icon && (
        <Icon name={item.icon} />
      )}
      {item.action?.tag === "attention" ? (
        <span className={styles.attentionLabel}>{item.label}</span>
      ) : (
        item.label
      )}
      {item.action?.tag === "attention" &&
        // The count always stands here, two digits wide, so nothing on the right moves. Until it
        // is read its place is kept and it claims nothing.
        (waiting === undefined ? (
          <span className={styles.count} data-pending="" aria-hidden="true">
            0
          </span>
        ) : (
          <span
            className={styles.count}
            data-quiet={waiting === 0 || undefined}
          >
            {shortCount(waiting)}
          </span>
        ))}
    </Link>
  );
  // Settings' pages are its tabs (SettingsSection), so its header has the app name alone.
  const entries: MenuEntry[] =
    !app || app.key === SETTINGS_GROUP
      ? []
      : headed(menuItems(app.items)).flatMap(({ section, entries: group }) => {
          // A heading with one visible entry is drawn as that entry.
          if (section && group.length > 1)
            return [
              {
                key: section.key,
                items: group,
                node: (
                  <MenuDropdown
                    key={location.href}
                    label={section.label}
                    trigger={
                      <>
                        {section.label}
                        <Icon name="caret" />
                      </>
                    }
                    triggerClass={styles.navLink}
                    items={group.map((item) => ({
                      ...item,
                      section: undefined,
                    }))}
                    current={group.some((item) => item.current)}
                  />
                ),
              },
            ];
          return group.map((item) => ({
            key: item.key,
            items: [{ ...item, section: undefined }],
            node: link(app.items.find((each) => each.key === item.key)!),
          }));
        });
  // The logo leads to all apps, and from there back to the page it was pressed on, as in Odoo.
  const logo = (
    <>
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
    </>
  );
  // The current app's name lists the apps. A phone has no room for the app's own menus, so there
  // they come first, and the other apps after them.
  const listed = apps.filter((each) => !phone || each.key !== appKey);
  const appList = listed.map((each) => {
    const [first] = menuItems(each.items);
    return {
      key: `app:${each.key}`,
      label: each.label,
      href: first.href,
      current: each.key === appKey,
      section: phone ? { key: "apps", label: "Apps" } : undefined,
    };
  });
  return (
    <div className={styles.shell}>
      <a className={styles.skip} href="#main">
        Skip to content
      </a>
      <header className={styles.topbar}>
        {previous ? (
          <button
            type="button"
            className={styles.brand}
            aria-label="SHISO: Previous view"
            title="Previous view"
            onClick={goBack}
          >
            {logo}
          </button>
        ) : (
          <Link
            to="/home"
            className={styles.brand}
            aria-label="SHISO: All apps"
            title="All apps"
            state={{ navigationKind: "menu", previous: true }}
          >
            {logo}
          </Link>
        )}
        {app && (
          <div className={styles.app}>
            <MenuDropdown
              key={location.href}
              label={`${app.label}: switch app`}
              trigger={
                <>
                  {app.label}
                  <Icon name="caret" />
                </>
              }
              triggerClass={styles.appName}
              current={
                app.key === SETTINGS_GROUP ||
                (phone && app.items.some((item) => item.key === current?.key))
              }
              items={[...(phone ? menuItems(app.items) : []), ...appList]}
            />
          </div>
        )}
        {phone ? (
          <span className={styles.gap} />
        ) : (
          <AppMenus
            key={app?.key ?? ""}
            entries={entries}
            moreKey={location.href}
          />
        )}
        <Systray groups={navigation.apps} />
        {bell?.items.map(link)}
        <GlobalSearch phone={phone} />
        <ShortcutSheet />
        {!phone && <ThemeMenu />}
        <MenuDropdown
          key={`account:${location.href}`}
          label="Account menu"
          triggerClass={styles.userButton}
          current={account.some((item) => item.key === current?.key)}
          placement="bottom end"
          header={
            <>
              <strong>{startData.user.display_name}</strong>
              <small>{startData.user.role_name}</small>
            </>
          }
          items={[
            ...menuItems(account),
            ...(phone ? themeItems : []),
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
          onSubmit={() => {
            signIn.signOutStarted();
            forgetApp();
            endPrefetching(queryClient);
          }}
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
          ghostBar={(listing?.list ?? false) && loading.busy}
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
