import { Suspense, type ComponentProps } from "react";
import { LazyRecord } from "./CollectionView";

export function LazyRecordPage(props: ComponentProps<typeof LazyRecord>) {
  return (
    <Suspense fallback={null}>
      <LazyRecord {...props} />
    </Suspense>
  );
}
