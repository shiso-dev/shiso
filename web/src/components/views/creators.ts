import { lazy, type ComponentType, type LazyExoticComponent } from "react";
import { registry } from "../../lib/registry";
import type { ModelConfig, ViewMetadata } from "../../lib/view-types";
import { later } from "../../lib/error-routing";

/** A model whose primary button opens a guided dialog instead of the plain create form. */
export const creators = registry.category<
  LazyExoticComponent<
    ComponentType<{
      config: ModelConfig;
      metadata: ViewMetadata;
      close: () => void;
    }>
  >
>("creators");
creators.add("agents.Host", lazy(later(() => import("./AddServer"))));
