import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { configWith, testConfig } from "../test/config";
import { server } from "../test/server";
import { ApiError, createApiClient } from "./client";

describe("api.url", () => {
  const api = createApiClient(testConfig);

  it("builds prefix + route", () => {
    expect(api.url("health")).toBe("/api/v1/health");
    expect(api.url("ask")).toBe("/api/v1/ask");
  });

  it("appends a sub-path with exactly one slash", () => {
    expect(api.url("sessions", "abc/events")).toBe("/api/v1/sessions/abc/events");
    expect(api.url("sessions", "/abc")).toBe("/api/v1/sessions/abc");
  });

  it("attaches a query string to the route itself", () => {
    expect(api.url("review", "?limit=50&offset=0")).toBe("/api/v1/review?limit=50&offset=0");
  });

  it("follows the config, not literals", () => {
    const moved = createApiClient({
      ...configWith({ prefix: "/svc/v2" }),
      routes: { ...testConfig.routes, health: "/healthz" },
    });
    expect(moved.url("health")).toBe("/svc/v2/healthz");
  });
});

describe("api.getJson", () => {
  it("sends no token: the session rides in the same-origin cookie", async () => {
    let seen: string | null = "unset";
    server.use(
      http.get("*/api/v1/sessions", ({ request }) => {
        seen = request.headers.get("authorization");
        return HttpResponse.json([]);
      }),
    );
    await createApiClient(testConfig).getJson("sessions");
    expect(seen).toBeNull();
  });

  it("raises ApiError with status and body", async () => {
    server.use(http.get("*/api/v1/sessions", () => HttpResponse.json({ detail: "no" }, { status: 401 })));
    const error = await createApiClient(testConfig).getJson("sessions").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 401, url: "/api/v1/sessions", body: { detail: "no" } });
  });
});

describe("401 handling", () => {
  it("retries once when the hook says so", async () => {
    let calls = 0;
    server.use(
      http.get("*/api/v1/sessions", () =>
        ++calls === 1 ? HttpResponse.json({ detail: "ended" }, { status: 401 }) : HttpResponse.json(["ok"]),
      ),
    );
    let hooked = 0;
    const api = createApiClient(testConfig, {
      onUnauthorized: async () => {
        hooked += 1;
        return true;
      },
    });
    expect(await api.getJson("sessions")).toEqual(["ok"]);
    expect([calls, hooked]).toEqual([2, 1]);
  });

  it("surfaces the 401 when the session ended", async () => {
    server.use(http.get("*/api/v1/sessions", () => HttpResponse.json({}, { status: 401 })));
    const api = createApiClient(testConfig, { onUnauthorized: async () => false });
    await expect(api.getJson("sessions")).rejects.toMatchObject({ status: 401 });
  });

  it("sends JSON bodies and treats 204 as null", async () => {
    let received: unknown = null;
    server.use(
      http.post("*/api/v1/auth/logout", async ({ request }) => {
        received = await request.json();
        return new HttpResponse(null, { status: 204 });
      }),
    );
    expect(await createApiClient(testConfig).postJson("auth", "logout", { a: 1 })).toBeNull();
    expect(received).toEqual({ a: 1 });
  });
});
