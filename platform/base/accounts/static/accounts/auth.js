/* A submitted form shows its button as loading (the app's loading look). Plain script, no
   dependencies; the form still submits normally. */
document.addEventListener("submit", function (event) {
  var button = event.target.querySelector("button[type=submit]");
  if (button) button.dataset.loading = "";
});
