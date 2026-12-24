import { usePageLocation } from "../../lib/use-page-location";
import type { ReactNode } from "react";
import { usePrefetch } from "../../lib/prefetch";
import { Link } from "@tanstack/react-router";
import { addressOf, breadcrumbTrail } from "../../lib/navigation";

export function RecordLink({
  to,
  label,
  children,
}: {
  to: string;
  label: string;
  children?: ReactNode;
}) {
  const location = usePageLocation();
  const prefetch = usePrefetch();
  // A record already in the trail is gone back to, at the address and pager it was left with.
  const breadcrumbs = breadcrumbTrail(location.state.breadcrumbs ?? [], {
    label,
    href: to,
  });
  const step = breadcrumbs.at(-1)!;
  const address = addressOf(step.href);
  return (
    <Link
      {...address}
      {...prefetch.onPath(address.to)}
      state={{
        navigationKind: "breadcrumb",
        pointer: false,
        recordTrail: step.recordTrail,
        breadcrumbs,
      }}
    >
      {children ?? label}
    </Link>
  );
}
