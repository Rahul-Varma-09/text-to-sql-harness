import { describe, expect, it, vi } from "vitest";

import { testConfig } from "../test/config";
import { ConfigError, loadRuntimeConfig, parseRuntimeConfig } from "./load";

type Raw = Record<string, Record<string, unknown>>;
const clone = () => structuredClone(testConfig) as unknown as Raw;
const part = (raw: Raw, name: string) => raw[name] as Record<string, unknown>;

describe("parseRuntimeConfig", () => {
  it("accepts what the backend serves", () => {
    const config = parseRuntimeConfig(clone());
    expect(config.api.prefix).toBe("/api/v1");
    expect(config.routes.health).toBe("/health");
    expect(config.uiRoutes.status).toBe("/status");
    expect(config.ui.features).toContain("chat");
  });

  it("lists every problem at once", () => {
    const raw = clone();
    Reflect.deleteProperty(part(raw, "routes"), "health");
    part(raw, "ui").streamTransport = "carrier-pigeon";
    part(raw, "ui").features = ["chat", "telepathy"];
    expect(() => parseRuntimeConfig(raw)).toThrowError(
      /routes\.health: expected text[\s\S]*ui\.streamTransport[\s\S]*unknown feature\(s\) telepathy/,
    );
  });

  it.each(["app", "api", "routes", "ui", "uiRoutes", "auth"])("requires the %s section", (name) => {
    const raw = clone();
    Reflect.deleteProperty(raw, name);
    expect(() => parseRuntimeConfig(raw)).toThrowError(`${name}: missing or not an object`);
  });

  it("rejects non-objects", () => {
    expect(() => parseRuntimeConfig(null)).toThrowError(ConfigError);
    expect(() => parseRuntimeConfig([1, 2])).toThrowError(ConfigError);
  });
});

describe("loadRuntimeConfig", () => {
  it("fetches and validates", async () => {
    const config = await loadRuntimeConfig("/api/v1/config");
    expect(config.app.name).toBe(testConfig.app.name);
  });

  it("reports HTTP errors", async () => {
    const fetchFn = vi.fn(async () => new Response("nope", { status: 503 }));
    await expect(loadRuntimeConfig("/cfg.json", fetchFn)).rejects.toThrowError("HTTP 503");
  });

  it("reports network errors", async () => {
    const fetchFn = vi.fn(async () => {
      throw new TypeError("connection refused");
    });
    await expect(loadRuntimeConfig("/cfg.json", fetchFn)).rejects.toThrowError(/Could not reach.*refused/);
  });

  it("needs a URL", async () => {
    await expect(loadRuntimeConfig("")).rejects.toThrowError("VITE_RUNTIME_CONFIG_URL is not set");
  });
});
