/// <reference types="vitest/config" />
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv, type ProxyOptions } from "vite";

/**
 * Dev proxy: read the API's runtime config once at start-up and proxy its path prefix, so
 * no API path is written here. If the API isn't running yet, start without a proxy.
 */
async function devProxy(env: Record<string, string>): Promise<Record<string, ProxyOptions>> {
  const target = env.VITE_DEV_PROXY_TARGET;
  const configUrl = env.VITE_RUNTIME_CONFIG_URL;
  if (!target || !configUrl) return {};
  try {
    const response = await fetch(new URL(configUrl, target));
    const config = (await response.json()) as { api?: { basePath?: string } };
    const basePath = config.api?.basePath;
    return basePath ? { [basePath]: { target, changeOrigin: true } } : {};
  } catch {
    console.warn(`[vite] API not reachable at ${target}; starting without a proxy`);
    return {};
  }
}

export default defineConfig(async ({ command, mode }) => {
  const env = loadEnv(mode, process.cwd(), "VITE_");
  return {
    plugins: [react(), tailwindcss()],
    server: command === "serve" && mode !== "test" ? { proxy: await devProxy(env) } : {},
    test: {
      environment: "jsdom",
      setupFiles: ["./src/test/setup.ts"],
      include: ["src/**/*.test.{ts,tsx}", "eslint-rules/**/*.test.{ts,js}"],
      testTimeout: 1000, // the T1 per-test limit, as in the Python suite
      // One file at a time: every file starts its own jsdom (~0.7 s), and running them all at
      // once made a file's first test miss the 1 s limit on a loaded laptop. Serial, no test
      // takes over 0.5 s, so the limit measures the test, not the machine.
      fileParallelism: false,
      restoreMocks: true,
    },
  };
});
