import { usePageLocation } from "../../lib/use-page-location";
import { reportError } from "../../lib/error-routing";
import { useState } from "react";
import { createPortal } from "react-dom";
import { useQuery } from "@tanstack/react-query";
import { usePrefetch } from "../../lib/prefetch";
import { useNavigate } from "@tanstack/react-router";
import { listQuery } from "../../lib/view-data";
import { addressOf, pagedCrumbs, records, rowHref } from "../../lib/navigation";
import { useServices } from "../../lib/services";
import { Icon } from "./Icon";
import { text } from "./Fields";
import styles from "./Views.module.css";
import { useRecordFrameHost } from "../PageFrame";

export function RecordPager({ titleField }: { titleField: string }) {
  const location = usePageLocation();
  const navigate = useNavigate();
  const { queryClient, startData } = useServices();
  const prefetch = usePrefetch();
  const trail = location.state.recordTrail;
  const [pending, setPending] = useState(false);
  const url = new URL(trail?.pageHref ?? "/", window.location.origin);
  const query = useQuery({
    ...listQuery(trail?.endpoint ?? "", url.search),
    enabled: Boolean(trail),
    staleTime: Infinity,
    refetchInterval: false,
    refetchOnMount: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const host = useRecordFrameHost("pager");
  if (!trail || !query.data || !host) return null;
  const currentPage = records(query.data);
  // The next or previous record on this page is known; read it before the click.
  function near(direction: number) {
    const row = trail && currentPage?.results[trail.index + direction];
    if (!trail || !row) return;
    if (trail.routeField || trail.parent) prefetch.path(rowHref(trail, row));
    else prefetch.record(trail.endpoint, row.id);
  }
  async function step(direction: number) {
    if (!trail || pending) return;
    setPending(true);
    try {
      let page = currentPage;
      let index = trail.index + direction;
      let pageHref = trail.pageHref;
      let start = trail.start;
      if (index < 0 || index >= page.results.length) {
        const link = direction > 0 ? page.next : page.previous;
        if (!link) return;
        const next = new URL(link, window.location.origin);
        start = Math.max(
          0,
          start +
            (direction > 0
              ? page.results.length
              : -Number(
                  next.searchParams.get("page_size") ?? startData.page_size,
                )),
        );
        next.searchParams.set("start", String(start));
        pageHref = trail.route + next.search;
        page = records(
          await queryClient.fetchQuery(listQuery(trail.endpoint, next.search)),
        );
        index = direction > 0 ? 0 : page.results.length - 1;
      }
      const record = page.results[index];
      if (!record) return;
      let href = rowHref(trail, record);
      const view = new URLSearchParams(location.searchStr).get("view");
      // a row that brings its own address is opened as by a click
      if (view && !trail.routeField && !href.includes("?"))
        href += `?view=${view}`;
      const live = location.state.breadcrumbs?.slice(0, -1);
      const crumbs = trail.crumbs
        ? pagedCrumbs(trail.crumbs, live ?? [])
        : (live ?? [{ label: trail.label, href: trail.listHref }]);
      const recordTrail = { ...trail, index, pageHref, start };
      await navigate({
        ...addressOf(href),
        state: {
          pointer: false,
          navigationKind: "breadcrumb",
          recordTrail,
          breadcrumbs: [
            ...crumbs,
            {
              label: text(record[trail.titleField ?? titleField]),
              href,
              recordTrail,
            },
          ],
        },
      });
    } catch (error) {
      reportError(error);
    } finally {
      setPending(false);
    }
  }
  return createPortal(
    <div
      className={styles.pager}
      role="group"
      aria-label="Records in this list"
    >
      <span>
        {trail.start + trail.index + 1} / {currentPage.count}
      </span>
      <span className={styles.pagerArrows}>
        <button
          className={styles.iconButton}
          aria-label="Previous record"
          aria-disabled={pending || trail.start + trail.index === 0}
          onClick={() => void step(-1)}
          onPointerEnter={() => near(-1)}
          onFocus={() => near(-1)}
        >
          <Icon name="previous" />
        </button>
        <button
          className={styles.iconButton}
          aria-label="Next record"
          aria-disabled={
            pending || trail.start + trail.index + 1 >= currentPage.count
          }
          onClick={() => void step(1)}
          onPointerEnter={() => near(1)}
          onFocus={() => near(1)}
        >
          <Icon name="next" />
        </button>
      </span>
    </div>,
    host,
  );
}
