import { lazy, Suspense } from "react";
import { fields, type FieldProps } from "./Fields";
import { later } from "../../lib/error-routing";
import { Pending } from "./KeptHeight";

const ApiTokens = lazy(later(() => import("./ApiTokens")));

/** The tokens of a service account on its page. The table and its windows load with that page,
 * not with the first screen. */
fields.add("api_tokens", (props: FieldProps) => (
  <Suspense fallback={<Pending />}>
    <ApiTokens {...props} />
  </Suspense>
));
