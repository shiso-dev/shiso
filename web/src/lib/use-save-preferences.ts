import type { Services } from "./services";
import { useServices } from "./services";
import { optimistic } from "./optimistic";
import { preferencesQuery, type InterfacePreferences } from "./interface-state";
import { applyTheme } from "./theme";

/** Save interface preferences: they show at once and roll back if the server says no. */
export function patchPreferences(
  services: Services,
  change: Partial<InterfacePreferences>,
) {
  return optimistic<InterfacePreferences, InterfacePreferences>(
    services.queryClient,
    preferencesQuery.queryKey,
    {
      apply: (current) => ({
        ...current,
        ...change,
        // only the changed routes are sent; the rest stay as they were while the save is in flight
        action_views: { ...current.action_views, ...change.action_views },
      }),
      send: () =>
        services.data.write<InterfacePreferences>(
          "/api/v1/interface-preferences",
          "PATCH",
          change,
        ),
      settle: (value) => value,
    },
  );
}

/** The one way to save an interface preference, for Preferences and the top-bar theme menu: it
 * shows the choice and the theme now, writes the server preference and keeps the sign-in cookie
 * in step. A refusal puts the old choice and theme back. */
export function useSavePreferences() {
  const services = useServices();
  return async function save(change: Partial<InterfacePreferences>) {
    if (change.theme) applyTheme(change.theme);
    const saved = await patchPreferences(services, change);
    const value = services.queryClient.getQueryData<InterfacePreferences>(
      preferencesQuery.queryKey,
    );
    if (value) applyTheme(value.theme);
    if (saved) services.notifications.notify("Preferences saved.");
  };
}
