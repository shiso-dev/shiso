import { lazy, Suspense } from "react";
import type { ComponentProps } from "react";
import type { ListView } from "./ListView";
import type { ViewMetadata, ViewNode } from "../../lib/view-types";
import { registry } from "../../lib/registry";
import { kept, later } from "../../lib/error-routing";
import { loadRecordForm } from "./record-form-code";

const imports = {
  list: () =>
    import("./ListView").then((module) => ({ default: module.ListView })),
  card: () => import("./CardView"),
  grouped: () => import("./GroupedList"),
  form: () =>
    import("./FormView").then((module) => ({ default: module.FormView })),
  workspace: () => import("./WorkspaceView"),
  record: () =>
    import("./RecordPage").then((module) => ({ default: module.RecordPage })),
};
const loaders = {
  list: kept(imports.list),
  card: kept(imports.card),
  grouped: kept(imports.grouped),
  form: kept(imports.form),
  workspace: kept(imports.workspace),
  record: kept(imports.record),
};
export const LazyList = lazy(later(loaders.list));
/** For the route loader: a record whose first tab draws a table needs the list with its rows. */
export const loadList = loaders.list;
/** The code a field of a page's first tab draws with: asked for along with the page's reads. */
export const loadPart = (field: ViewNode) =>
  field.related?.list
    ? loaders.list()
    : field.widget === "module_description"
      ? import("./ModuleDescription")
      : undefined;
const Card = lazy(later(loaders.card));
export const LazyGrouped = lazy(later(loaders.grouped));
const LazyForm = lazy(later(loaders.form));
const LazyWorkspace = lazy(later(loaders.workspace));
// Only a record needs the record page: a list route does not pay for it (U5b size gate).
export const LazyRecord = lazy(later(loaders.record));
/** Loads the view chunks a page will draw, so the route loader (decision 0175) holds the screen
 * until they are in and a page never shows a frame with an empty body. A list with no `view` in
 * its address may be shown as cards by the saved choice, so both are loaded. */
export function loadViews(pathname: string, search: string) {
  const [, , id] = pathname.split("/");
  const params = new URLSearchParams(search);
  const view = params.get("view");
  if (id) {
    // The form's code starts with the page. Only a new record's page, which is the form, waits
    // for it: a record shows without it, and then only Edit may wait (`later` handles a loss).
    const form = loadRecordForm();
    if (id !== "new")
      void form.then(
        () => {},
        () => {},
      );
    return [
      id === "new" ? Promise.all([loaders.record(), form]) : loaders.record(),
      loaders.form(),
      ...(view === "workspace" ? [loaders.workspace()] : []),
    ];
  }
  const rows = [
    ...(view !== "card" ? [loaders.list()] : []),
    ...(view !== "list" ? [loaders.card()] : []),
  ];
  return params.has("group_by") ? [...rows, loaders.grouped()] : rows;
}
export const viewTypes = registry.category<unknown>("view_types");
viewTypes.add("list", LazyList);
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
  ) as typeof Card | typeof LazyList;
  return (
    <Suspense fallback={null}>
      <Renderer {...props} />
    </Suspense>
  );
}
