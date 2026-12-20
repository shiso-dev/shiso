import { usePageLocation } from "../../lib/use-page-location";
import type { ReactNode } from "react";
import { usePrefetch } from "../../lib/prefetch";
import { Link } from "@tanstack/react-router";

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
  // `to` may carry a query (a workspace link); the router takes the path and search apart.
  const [path, query = ""] = to.split("?");
  return (
    <Link
      to={path}
      {...prefetch.onPath(path)}
      search={() => Object.fromEntries(new URLSearchParams(query))}
      state={{
        navigationKind: "breadcrumb",
        pointer: false,
        recordTrail: undefined,
        breadcrumbs: [
          ...(location.state.breadcrumbs ?? []),
          { label, href: to },
        ],
      }}
    >
      {children ?? label}
    </Link>
  );
}
