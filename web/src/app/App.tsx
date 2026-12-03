import { useEffect, useState } from "react";
import { createBrowserRouter, RouterProvider } from "react-router";

import type { RuntimeConfig } from "../config";
import { Providers } from "./Providers";
import { buildRoutes } from "./routes";

/** Applies title, theme and locale from config to the document, on every page. */
export function useDocumentSettings(config: RuntimeConfig) {
  useEffect(() => {
    document.title = config.ui.appTitle;
    document.documentElement.dataset.theme = config.ui.theme;
    document.documentElement.lang = config.ui.defaultLocale;
  }, [config.ui.appTitle, config.ui.theme, config.ui.defaultLocale]);
}

export function App({ config }: { config: RuntimeConfig }) {
  const [router] = useState(() => createBrowserRouter(buildRoutes(config)));
  return (
    <Providers config={config}>
      <RouterProvider router={router} />
    </Providers>
  );
}
