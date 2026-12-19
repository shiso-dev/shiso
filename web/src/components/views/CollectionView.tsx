import { lazy, Suspense } from "react";
import type { ComponentProps } from "react";
import type { ListView } from "./ListView";
import type { ViewMetadata } from "../../lib/view-types";
import { registry } from "../../lib/registry";

const imports = {
  list: () =>
    import("./ListView").then((module) => ({ default: module.ListView })),
  card: () => import("./CardView"),
  grouped: () => import("./GroupedList"),
  form: () =>
    import("./FormView").then((module) => ({ default: module.FormView })),
  workspace: () => import("./WorkspaceView"),
};
type Name = keyof typeof imports;
const arrived = new Map<Name, unknown>();
/** A view chunk, remembered once it is in. `lazy` asks for it again when it first draws: a
 * module that has arrived is answered at once (a thenable that calls back synchronously), so the
 * page does not commit an empty Suspense fallback, which React then holds for about 300 ms. */
function loader<N extends Name>(
  name: N,
): () => ReturnType<(typeof imports)[N]> {
  return () => {
    if (arrived.has(name))
      return {
        then: (resolve: (module: unknown) => void) =>
          resolve(arrived.get(name)),
      } as ReturnType<(typeof imports)[N]>;
    const loading = imports[name]() as Promise<unknown>;
    return loading.then((module) => {
      arrived.set(name, module);
      return module;
    }) as ReturnType<(typeof imports)[N]>;
  };
}
const loaders = {
  list: loader("list"),
  card: loader("card"),
  grouped: loader("grouped"),
  form: loader("form"),
  workspace: loader("workspace"),
};
const List = lazy(loaders.list);
const Card = lazy(loaders.card);
export const LazyGrouped = lazy(loaders.grouped);
const LazyForm = lazy(loaders.form);
const LazyWorkspace = lazy(loaders.workspace);
/** Loads the view chunks a page will draw, so the route loader (decision 0175) holds the screen
 * until they are in and a page never shows a frame with an empty body. A list with no `view` in
 * its address may be shown as cards by the saved choice, so both are loaded. */
export function loadViews(pathname: string, search: string) {
  const [, , id] = pathname.split("/");
  const params = new URLSearchParams(search);
  const view = params.get("view");
  if (id) return [view === "workspace" ? loaders.workspace() : loaders.form()];
  const rows = [
    ...(view !== "card" ? [loaders.list()] : []),
    ...(view !== "list" ? [loaders.card()] : []),
  ];
  return params.has("group_by") ? [...rows, loaders.grouped()] : rows;
}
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
    <Suspense fallback={null}>
      <Renderer {...props} />
    </Suspense>
  );
}
