import { useState } from "react";
import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import type { StartData } from "./api/start-data";
import { createServices, ServicesContext } from "./lib/services";
import { makeRouter } from "./router";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { ErrorDialogHost } from "./components/ErrorDialog";

export function App({
  startData,
  router,
}: {
  startData: StartData;
  router?: ReturnType<typeof makeRouter>;
}) {
  const [services] = useState(() => createServices(startData));
  const [appRouter] = useState(() => router ?? makeRouter());
  return (
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <ErrorBoundary>
          <RouterProvider router={appRouter} />
        </ErrorBoundary>
        <ErrorDialogHost />
      </QueryClientProvider>
    </ServicesContext.Provider>
  );
}
