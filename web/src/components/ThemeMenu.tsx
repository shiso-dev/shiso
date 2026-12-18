import { useQuery } from "@tanstack/react-query";
import { preferencesQuery } from "../lib/interface-state";
import { useSavePreferences } from "../lib/use-save-preferences";
import type { ThemeChoice } from "../lib/theme";
import { MenuDropdown, type DropdownItem } from "./MenuDropdown";
import { Icon } from "./views/Icon";
import styles from "./Shell.module.css";

const CHOICES: [ThemeChoice, string][] = [
  ["light", "Light"],
  ["dark", "Dark"],
  ["system", "System"],
];

/** The theme choices as menu items, saved by the one Preferences save path. `prefix` words them
 * for the account menu on a phone ("Light theme"), where the top bar has no room for the button. */
export function useThemeItems(prefix = ""): DropdownItem[] {
  const preferences = useQuery(preferencesQuery);
  const save = useSavePreferences();
  return CHOICES.map(([value, label]) => ({
    key: `theme-${value}`,
    label: prefix ? `${label} theme` : label,
    current: preferences.data?.theme === value,
    onAction: () => void save({ theme: value }),
  }));
}

/** The top-bar theme button (mock-b): Light, Dark or System, saved like the Preferences choice. */
export function ThemeMenu() {
  const items = useThemeItems();
  return (
    <MenuDropdown
      label="Theme"
      trigger={<Icon name="moon" />}
      triggerClass={styles.themeButton}
      placement="bottom end"
      items={items}
    />
  );
}
