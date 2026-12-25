import { lazy, Suspense } from "react";
import { fields, type FieldProps } from "./Fields";
import { later } from "../../lib/error-routing";

const AccessGrants = lazy(later(() => import("./AccessGrants")));

/** A person's access as lines (role, limited to, expires) with Revoke, and Grant access. The
 * lines and their dialogs load with the person form, not with the first screen. */
fields.add("access", (props: FieldProps) => (
  <Suspense fallback={null}>
    <AccessGrants {...props} />
  </Suspense>
));
