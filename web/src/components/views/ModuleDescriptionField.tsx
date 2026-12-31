import { lazy, Suspense } from "react";
import { fields, text } from "./Fields";
import { later } from "../../lib/error-routing";

// Only a module's page draws a description: the frame loads with it, not with every record.
const ModuleDescription = lazy(later(() => import("./ModuleDescription")));

fields.add("module_description", ({ value, node }) =>
  text(value) ? (
    <Suspense fallback={null}>
      <ModuleDescription url={text(value)} label={node.label} />
    </Suspense>
  ) : null,
);
