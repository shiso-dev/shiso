import { lazy } from "react";
import { view_widgets } from "../../components/views/Fields";
import { registry } from "../../lib/registry";
import { Bell } from "./Bell";
import { later } from "../../lib/error-routing";

// The chatter loads with the first record that has one, not with the first screen.
view_widgets.add("chatter", lazy(later(() => import("./Chatter"))));
// Under the key of its menu (`mail_notification_views.xml`): no module, no menu, no bell.
registry.category("systray").add("mail.menu_inbox", Bell);
// The section of Preferences, under the same key: loaded with that page, not before.
registry.category("preferences").add(
  "mail.menu_inbox",
  later(() => import("./NotificationPreference")),
);
registry
  .category("bulk_actions")
  .add("read", lazy(later(() => import("./MarkRead"))));
