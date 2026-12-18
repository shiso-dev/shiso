export type ThemeChoice = "light" | "dark" | "system";

/** The choice is also kept in a first-party cookie, so the server-rendered sign-in pages (drawn
 * before anyone is known) open in the same theme. It holds no personal data. */
export const THEME_COOKIE = "shiso_theme";
const YEAR_SECONDS = 365 * 24 * 60 * 60;

/** Show a theme choice now. Mirrors accounts/static/accounts/theme.js, which sets it before
 * first paint and keeps "system" in step with the device. */
export function applyTheme(choice: ThemeChoice) {
  const root = document.documentElement;
  root.dataset.themeChoice = choice;
  root.dataset.theme =
    choice === "system"
      ? matchMedia("(prefers-color-scheme: dark)").matches
        ? "dark"
        : "light"
      : choice;
  document.cookie = `${THEME_COOKIE}=${choice}; Path=/; Max-Age=${YEAR_SECONDS}; SameSite=Lax${
    location.protocol === "https:" ? "; Secure" : ""
  }`;
}
