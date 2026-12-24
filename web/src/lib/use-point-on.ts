import { useEffect } from "react";
import { useNavigate, useRouter } from "@tanstack/react-router";
import { addressOf, landedTrail } from "./navigation";
import { usePageLocation } from "./use-page-location";

/** An address that is not a page of its own points on to the page its record lives in. */
export function usePointOn(href: string | null | undefined) {
  const { pathname, hash, state } = usePageLocation();
  const navigate = useNavigate();
  const { history } = useRouter();
  useEffect(() => {
    // The answer can come after the person has already gone to another page.
    if (!href || history.location.pathname !== pathname) return;
    const breadcrumbs = landedTrail(state.breadcrumbs, pathname, href);
    const address = addressOf(href);
    void navigate({
      ...address,
      // As a redirect does: the tab that was asked for stays, unless the new address names one.
      hash: address.hash ?? (hash.replace(/^#/, "") || undefined),
      replace: true,
      state: {
        ...state,
        breadcrumbs,
        recordTrail: breadcrumbs?.at(-1)?.recordTrail ?? state.recordTrail,
      },
    });
  }, [href, pathname, hash, state, navigate, history]);
}
