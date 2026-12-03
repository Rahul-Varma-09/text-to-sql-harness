import { createContext, use, type ReactNode } from "react";

import type { RuntimeConfig } from "./types";

const ConfigContext = createContext<RuntimeConfig | null>(null);

export function ConfigProvider({ config, children }: { config: RuntimeConfig; children: ReactNode }) {
  return <ConfigContext value={config}>{children}</ConfigContext>;
}

/** The runtime config. Components read every setting through this, never from literals. */
export function useConfig(): RuntimeConfig {
  const config = use(ConfigContext);
  if (!config) throw new Error("useConfig must be used inside <ConfigProvider>");
  return config;
}
