import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { MenuDropdown, type DropdownItem } from "../../components/MenuDropdown";
import shell from "../../components/Shell.module.css";
import { age, text } from "../../components/views/Fields";
import { Icon } from "../../components/views/Icon";
import { reportError } from "../../lib/error-routing";
import { shortCount } from "../../lib/limits";
import { recordName } from "../../lib/record-name";
import { useServices } from "../../lib/services";
import { usePageLocation } from "../../lib/use-page-location";
import { listQuery } from "../../lib/view-data";
import type { RecordData } from "../../lib/view-types";
import { INBOX, useMarkRead } from "./inbox";
import styles from "./Bell.module.css";
import { later } from "../../lib/error-routing";

const SHOWN = 5; // on a phone "View all" stays in sight below them
const unreadQuery = listQuery(INBOX, `?filter=unread&page_size=${SHOWN}`);
const readQuery = listQuery(INBOX, `?filter=read&page_size=${SHOWN}`);

const SHORT = 80; // two lines on a phone, so that "View all" stays in sight below eight of them
const short = (words: string) =>
  words.length > SHORT ? `${words.slice(0, SHORT - 1).trimEnd()}…` : words;

const entry =
  (section: DropdownItem["section"], opened?: (id: number) => void) =>
  (row: RecordData): DropdownItem => ({
    key: String(row.id),
    // the project is cut first, so the name of the place stays in sight
    lead: row.record_context ? `${text(row.record_context)} / ` : "",
    label: recordName(row, "record", "record_context", true),
    description: [
      text(row.record_type),
      age(new Date(text(row.created_at))),
      `${text(row.author)}: ${short(text(row.text))}`,
    ]
      .filter(Boolean)
      .join(" · "),
    href: text(row.href),
    // Only one's own account has no kind, and its page has no chatter that would mark it read.
    onAction:
      row.record_type || !opened ? undefined : () => opened(Number(row.id)),
    section,
  });

/** The bell of the header: how many notifications are unread, the latest ones, and the way to all
 * of them. Opening a record marks its own as read (`Chatter`). */
export function Bell({ href }: { href: string }) {
  const { queryClient, startData } = useServices();
  const markRead = useMarkRead();
  const { pathname } = usePageLocation();
  const unread = useQuery(unreadQuery);
  // The rest of the menu is read when somebody is about to open it.
  const [wanted, setWanted] = useState(false);
  const earlier = useQuery({ ...readQuery, enabled: wanted });
  useEffect(() => {
    void queryClient.refetchQueries({ ...unreadQuery, stale: true });
  }, [pathname, queryClient]);
  useEffect(() => {
    if (!startData.live) return;
    const page = new AbortController();
    void later(() => import("./live"))().then(({ follow }) =>
      follow(page.signal, () => {
        void queryClient.invalidateQueries({ queryKey: ["list", INBOX] });
        // The record that is open shows its new message too, and then marks it read.
        void queryClient.invalidateQueries({ queryKey: ["chatter"] });
      }),
    );
    return () => page.abort();
  }, [startData.live, queryClient]);
  const count = unread.data?.count ?? 0;
  const latest = unread.data?.results ?? [];
  const opened = (id: number) =>
    void markRead({ ids: [id] }, true).catch(
      (error) => void reportError(error),
    );
  const items = [
    ...latest.map(entry({ key: "unread", label: "Unread" }, opened)),
    ...(earlier.data?.results ?? [])
      .slice(0, SHOWN - latest.length)
      .map(entry({ key: "read", label: "Read" })),
  ];
  const nothing =
    unread.isError || earlier.isError
      ? "Notifications could not be loaded."
      : unread.data && earlier.data
        ? "No notifications yet."
        : "Loading";
  return (
    <MenuDropdown
      label={count ? `Inbox, ${count} unread` : "Inbox"}
      trigger={
        <span className={styles.bell}>
          <Icon name="bell" />
          {count > 0 && (
            <span className={styles.badge} aria-hidden="true">
              {shortCount(count)}
            </span>
          )}
        </span>
      }
      triggerClass={`${shell.themeButton} ${styles.trigger}`}
      current={pathname === href}
      placement="bottom end"
      onIntent={() => {
        setWanted(true);
        if (earlier.isStale) void earlier.refetch();
      }}
      items={[
        ...(items.length
          ? items
          : [
              {
                key: "none",
                label: nothing,
                disabled: true,
              },
            ]),
        ...(latest.length
          ? [
              {
                key: "mark",
                label: "Mark all read",
                onAction: () =>
                  void markRead({ up_to: Number(latest[0].id) }).catch(
                    (error) => void reportError(error),
                  ),
              },
            ]
          : []),
        {
          key: "all",
          label: "View all",
          href,
          separator: !latest.length && !items.length,
        },
      ]}
    />
  );
}
