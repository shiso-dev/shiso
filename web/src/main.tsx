import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./tokens/tokens.css";
import { parseStartData } from "./api/start-data";
import { installErrorHandlers } from "./lib/error-routing";
import "./features/monitoring/HealthPanel"; // registers the health_panel field widget
import "./features/mail/register"; // registers the chatter of the forms
import "./features/logs/LogsPanel"; // registers the logs_panel field widget

installErrorHandlers();
const root = document.getElementById("root");
if (!root) throw new Error("The app root is missing.");
createRoot(root).render(
  <StrictMode>
    <App startData={parseStartData(document.getElementById("start-data"))} />
  </StrictMode>,
);
