import { createContext, use, useEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from "react";

import type { ApiClientOptions } from "../api";
import { useConfig } from "../config";
import { AuthSession, type SessionState } from "./session";
import type { Role } from "./types";

export interface AuthValue extends SessionState {
  login(userId: string, password: string): Promise<void>;
  logout(): Promise<void>;
  hasAnyRole(roles: readonly Role[]): boolean;
  /** Options for the app's API client: signing out when a request gets 401. */
  apiOptions: ApiClientOptions;
}

const AuthContext = createContext<AuthValue | null>(null);

export function AuthProvider({ children, session }: { children: ReactNode; session?: AuthSession }) {
  const config = useConfig();
  const [current] = useState(() => session ?? new AuthSession(config));
  const state = useSyncExternalStore(current.subscribe, current.getSnapshot);

  useEffect(() => {
    void current.start();
    return current.dispose;
  }, [current]);

  const apiOptions = useMemo<ApiClientOptions>(
    () => ({ onUnauthorized: current.onUnauthorized }),
    [current],
  );

  const value = useMemo<AuthValue>(
    () => ({
      ...state,
      login: current.login,
      logout: current.logout,
      hasAnyRole: (roles) => state.me?.app_roles.some((role) => roles.includes(role)) ?? false,
      apiOptions,
    }),
    [state, current, apiOptions],
  );

  return <AuthContext value={value}>{children}</AuthContext>;
}

export function useAuth(): AuthValue {
  const auth = use(AuthContext);
  if (!auth) throw new Error("useAuth must be used inside <AuthProvider>");
  return auth;
}
