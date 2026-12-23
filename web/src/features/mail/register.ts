import { lazy } from "react";
import { view_widgets } from "../../components/views/Fields";

// The chatter loads with the first record that has one, not with the first screen.
view_widgets.add(
  "chatter",
  lazy(() => import("./Chatter")),
);
