import { lazy, Suspense, type ComponentProps } from "react";
import { Skeleton } from "./Skeleton";

// Only a record needs the record page: a list route does not pay for it (U5b size gate).
const RecordPage = lazy(() =>
  import("./RecordPage").then((module) => ({ default: module.RecordPage })),
);

export function LazyRecordPage(props: ComponentProps<typeof RecordPage>) {
  return (
    <Suspense fallback={<Skeleton shape="form" buttons />}>
      <RecordPage {...props} />
    </Suspense>
  );
}
