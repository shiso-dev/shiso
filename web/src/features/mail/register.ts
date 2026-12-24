import { lazy } from "react";
import { view_widgets } from "../../components/views/Fields";
import { registry } from "../../lib/registry";
import { Bell } from "./Bell";

// The chatter loads with the first record that has one, not with the first screen.
view_widgets.add(
  "chatter",
  lazy(() => import("./Chatter")),
);
// Under the key of its menu (`mail_notification_views.xml`): no module, no menu, no bell.
registry.category("systray").add("mail.menu_inbox", Bell);
registry.category("bulk_actions").add(
  "read",
  lazy(() => import("./MarkRead")),
);
