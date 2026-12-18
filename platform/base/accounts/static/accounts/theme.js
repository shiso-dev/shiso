/* Sets the theme before first paint (decision 0130). The server writes the person's choice into
   <html data-theme-choice>; "system" follows the device and keeps following it. Plain script,
   no dependencies, loaded from the head so a dark user never sees a light flash. */
(function () {
  var root = document.documentElement;
  var dark = window.matchMedia("(prefers-color-scheme: dark)");
  function apply() {
    var choice = root.dataset.themeChoice;
    root.dataset.theme = choice === "system" ? (dark.matches ? "dark" : "light") : choice;
  }
  apply();
  dark.addEventListener("change", apply);
})();
