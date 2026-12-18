import { lazy, Suspense } from "react";
import { Skeleton } from "./Skeleton";
import type { ComponentProps } from "react";
import type { ListView } from "./ListView";
import type { ViewMetadata } from "../../lib/view-types";
import { registry } from "../../lib/registry";

const List = lazy(() =>
  import("./ListView").then((module) => ({ default: module.ListView })),
);
const Card = lazy(() => import("./CardView"));
const LazyForm = lazy(() =>
  import("./FormView").then((module) => ({ default: module.FormView })),
);
const LazyWorkspace = lazy(() => import("./WorkspaceView"));
export const viewTypes = registry.category<unknown>("view_types");
viewTypes.add("list", List);
viewTypes.add("card", Card);
viewTypes.add("form", LazyForm);
viewTypes.add("workspace", LazyWorkspace);
export function Form(props: ComponentProps<typeof LazyForm>) {
  const Renderer = viewTypes.get("form") as typeof LazyForm;
  return <Renderer {...props} />;
}
export function Workspace(props: ComponentProps<typeof LazyWorkspace>) {
  const Renderer = viewTypes.get("workspace") as typeof LazyWorkspace;
  return <Renderer {...props} />;
}
export type CollectionProps = ComponentProps<typeof ListView> & {
  card?: ViewMetadata["card"];
  view: "card" | "list";
};
export function CollectionView(props: CollectionProps) {
  const Renderer = viewTypes.get(
    props.view === "card" && props.card ? "card" : "list",
  ) as typeof Card | typeof List;
  return (
    <Suspense fallback={<Skeleton shape="list" />}>
      <Renderer {...props} />
    </Suspense>
  );
}
