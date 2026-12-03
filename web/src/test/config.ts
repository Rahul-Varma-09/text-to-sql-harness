import type { RuntimeConfig } from "../config";
import fixture from "./runtime-config.fixture.json";

/**
 * The runtime config the backend builds from .env.test. Regenerate with
 * `make web-fixture`; tests/unit/app/test_app.py fails if it drifts from the backend.
 */
export const testConfig = fixture as unknown as RuntimeConfig;

export function configWith(overrides: {
  features?: RuntimeConfig["ui"]["features"];
  uiRoutes?: Partial<RuntimeConfig["uiRoutes"]>;
  prefix?: string;
  pollIntervalMs?: number;
}): RuntimeConfig {
  return {
    ...testConfig,
    api: { ...testConfig.api, prefix: overrides.prefix ?? testConfig.api.prefix },
    ui: {
      ...testConfig.ui,
      features: overrides.features ?? testConfig.ui.features,
      pollIntervalMs: overrides.pollIntervalMs ?? testConfig.ui.pollIntervalMs,
    },
    uiRoutes: { ...testConfig.uiRoutes, ...overrides.uiRoutes },
  };
}
