import { lazy, type ComponentType, type LazyExoticComponent } from "react";
import { registry } from "../../lib/registry";

export interface ClientActionProps {
  parameters: Record<string, string>;
}
export const clientActions =
  registry.category<LazyExoticComponent<ComponentType<ClientActionProps>>>(
    "actions",
  );
clientActions.add(
  "attention",
  lazy(() => import("./Attention")),
);
clientActions.add(
  "preferences",
  lazy(() => import("./Preferences")),
);
clientActions.add(
  "security",
  lazy(() => import("./Security")),
);
clientActions.add(
  "service_accounts",
  lazy(() => import("./ServiceAccounts")),
);
