import OwnSessions from "./OwnSessions";
import TrustedBrowsers from "./TrustedBrowsers";
import TwoStep from "./TwoStep";

/** Preferences, the Security tab. */
export default function PreferencesSecurity() {
  return (
    <>
      <TwoStep />
      <OwnSessions />
      <TrustedBrowsers />
    </>
  );
}
