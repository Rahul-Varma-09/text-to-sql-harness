import { QueryClient } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";

import { Providers } from "../app/Providers";
import { buildRoutes } from "../app/routes";
import type { RuntimeConfig } from "../config";
import { FakeAskBackend } from "./askBackend";
import { FakeAuthBackend } from "./authBackend";
import { FakeForecastsBackend } from "./forecastsBackend";
import { FakeGovernanceBackend } from "./governanceBackend";
import { FakeInsightsBackend } from "./insightsBackend";
import { FakeReviewBackend } from "./reviewBackend";
import { FakeSemanticBackend } from "./semanticBackend";
import { FakeSourcesBackend } from "./sourcesBackend";
import { server } from "./server";

/** A fake auth API served through MSW for this test. */
export function installAuthBackend(config: RuntimeConfig): FakeAuthBackend {
  const backend = new FakeAuthBackend(config);
  server.use(...backend.handlers());
  return backend;
}

/** A fake sources and catalog API served through MSW for this test. */
export function installSourcesBackend(config: RuntimeConfig): FakeSourcesBackend {
  const backend = new FakeSourcesBackend(config);
  server.use(...backend.handlers());
  return backend;
}

/** A fake review queue API served through MSW for this test. */
export function installReviewBackend(config: RuntimeConfig): FakeReviewBackend {
  const backend = new FakeReviewBackend(config);
  server.use(...backend.handlers());
  return backend;
}

/** A fake streaming ask API served through MSW for this test. */
export function installAskBackend(config: RuntimeConfig): FakeAskBackend {
  const backend = new FakeAskBackend(config);
  server.use(...backend.handlers());
  return backend;
}

/** Fake approvals and admin APIs served through MSW for this test. */
export function installGovernanceBackend(config: RuntimeConfig): FakeGovernanceBackend {
  const backend = new FakeGovernanceBackend(config);
  server.use(...backend.handlers());
  return backend;
}

/** A fake insights API served through MSW for this test. */
export function installInsightsBackend(config: RuntimeConfig): FakeInsightsBackend {
  const backend = new FakeInsightsBackend(config);
  server.use(...backend.handlers());
  return backend;
}

/** A fake forecasts API served through MSW for this test. */
export function installForecastsBackend(config: RuntimeConfig): FakeForecastsBackend {
  const backend = new FakeForecastsBackend(config);
  server.use(...backend.handlers());
  return backend;
}

/** A fake semantic store API served through MSW for this test. */
export function installSemanticBackend(config: RuntimeConfig): FakeSemanticBackend {
  const backend = new FakeSemanticBackend(config);
  server.use(...backend.handlers());
  return backend;
}

/** Renders the whole app (providers, auth, routes) at ``path`` with an in-memory router. */
export function renderApp(config: RuntimeConfig, path: string) {
  const router = createMemoryRouter(buildRoutes(config), { initialEntries: [path] });
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <Providers config={config} queryClient={queryClient}>
      <RouterProvider router={router} />
    </Providers>,
  );
  return { ...view, router };
}
