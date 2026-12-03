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
  it("sends the bearer token when there is one", async () => {
    let seen: string | null = null;
    server.use(
      http.get("*/api/v1/sessions", ({ request }) => {
        seen = request.headers.get("authorization");
        return HttpResponse.json([]);
      }),
    );
    await createApiClient(testConfig, { getToken: () => "tok" }).getJson("sessions");
    expect(seen).toBe("Bearer tok");
  });

  it("raises ApiError with status and body", async () => {
    server.use(http.get("*/api/v1/sessions", () => HttpResponse.json({ detail: "no" }, { status: 401 })));
    const error = await createApiClient(testConfig).getJson("sessions").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 401, url: "/api/v1/sessions", body: { detail: "no" } });
  });
});

describe("401 handling", () => {
  it("retries once with the renewed token", async () => {
    let token = "old";
    const seen: (string | null)[] = [];
    server.use(
      http.get("*/api/v1/sessions", ({ request }) => {
        seen.push(request.headers.get("authorization"));
        return request.headers.get("authorization") === "Bearer new"
          ? HttpResponse.json(["ok"])
          : HttpResponse.json({ detail: "expired" }, { status: 401 });
      }),
    );
    const rejected: (string | null)[] = [];
    const api = createApiClient(testConfig, {
      getToken: () => token,
      onUnauthorized: async (stale) => {
        rejected.push(stale);
        token = "new";
        return true;
      },
    });
    expect(await api.getJson("sessions")).toEqual(["ok"]);
    expect(seen).toEqual(["Bearer old", "Bearer new"]);
    expect(rejected).toEqual(["old"]);
  });

  it("surfaces the 401 when renewal fails", async () => {
    server.use(http.get("*/api/v1/sessions", () => HttpResponse.json({}, { status: 401 })));
    const api = createApiClient(testConfig, { getToken: () => "t", onUnauthorized: async () => false });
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
