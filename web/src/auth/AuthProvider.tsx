import { createContext, use, useEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from "react";

import type { ApiClientOptions } from "../api";
import { useConfig } from "../config";
import { AuthSession, type SessionState } from "./session";
import type { Role } from "./types";

export interface AuthValue extends SessionState {
  login(email: string, password: string): Promise<void>;
  logout(): Promise<void>;
  changePassword(current: string, next: string): Promise<void>;
  hasAnyRole(roles: readonly Role[]): boolean;
  /** Options for the app's API client: the token, and renewal on 401. */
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
    () => ({ getToken: current.getToken, onUnauthorized: current.renew }),
    [current],
  );

  const value = useMemo<AuthValue>(
    () => ({
      ...state,
      login: current.login,
      logout: current.logout,
      changePassword: current.changePassword,
      hasAnyRole: (roles) => state.me?.roles.some((role) => roles.includes(role)) ?? false,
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
