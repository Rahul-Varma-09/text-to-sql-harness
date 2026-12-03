import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";

import { createApiClient } from "../api";
import type { RuntimeConfig } from "../config";
import { testConfig } from "./config";

/** MSW handlers built from the route config, so mocks follow the same URLs as the app. */
export function handlersFor(config: RuntimeConfig) {
  const api = createApiClient(config);
  return [
    http.get(`*${api.url("health")}`, () =>
      HttpResponse.json({ status: "ok", app: config.app.name, env: config.app.env, version: "0.1.0" }),
    ),
    http.get(`*${api.url("config")}`, () => HttpResponse.json(config)),
  ];
}

export const server = setupServer(...handlersFor(testConfig));
