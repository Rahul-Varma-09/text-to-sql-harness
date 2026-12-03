import { createContext, use, useMemo, type ReactNode } from "react";

import { useConfig } from "../config";
import { createApiClient, type ApiClient, type ApiClientOptions } from "./client";

const ApiContext = createContext<ApiClient | null>(null);

export function ApiProvider({ children, options }: { children: ReactNode; options?: ApiClientOptions }) {
  const config = useConfig();
  const client = useMemo(() => createApiClient(config, options), [config, options]);
  return <ApiContext value={client}>{children}</ApiContext>;
}

/** The API client for the signed-in user: sends the access token, renews it on 401. */
export function useApi(): ApiClient {
  const client = use(ApiContext);
  if (!client) throw new Error("useApi must be used inside <ApiProvider>");
  return client;
}
