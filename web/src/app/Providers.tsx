import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";

import { ApiProvider } from "../api";
import { AuthProvider, useAuth } from "../auth";
import { ConfigProvider, type RuntimeConfig } from "../config";
import { useDocumentSettings } from "./App";

function AuthorisedApi({ children }: { children: ReactNode }) {
  const auth = useAuth();
  return <ApiProvider options={auth.apiOptions}>{children}</ApiProvider>;
}

/** Config, then auth (which owns the access token), then the API client that uses it. */
export function Providers({
  config,
  queryClient,
  children,
}: {
  config: RuntimeConfig;
  queryClient?: QueryClient;
  children: ReactNode;
}) {
  const [client] = useState(() => queryClient ?? new QueryClient());
  useDocumentSettings(config);
  return (
    <ConfigProvider config={config}>
      <AuthProvider>
        <AuthorisedApi>
          <QueryClientProvider client={client}>{children}</QueryClientProvider>
        </AuthorisedApi>
      </AuthProvider>
    </ConfigProvider>
  );
}
