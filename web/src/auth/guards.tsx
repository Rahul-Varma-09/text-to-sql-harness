import { Lock } from "lucide-react";
import type { ReactNode } from "react";
import { Navigate, useLocation } from "react-router";

import { useConfig } from "../config";
import { Card, EmptyState, Loading, PageHeader } from "../ui";
import { useAuth } from "./AuthProvider";
import type { Role } from "./types";

/** Signed-in users only; anyone else goes to the login page and comes back afterwards. A
 * user who must change their password is held on the account page until they do. */
export function RequireAuth({ children }: { children: ReactNode }) {
  const auth = useAuth();
  const { uiRoutes } = useConfig();
  const location = useLocation();
  if (auth.status === "loading") {
    return (
      <div className="p-8">
        <Loading>Signing you in…</Loading>
      </div>
    );
  }
  if (auth.status === "anonymous" || !auth.me) {
    return <Navigate to={uiRoutes.login} replace state={{ from: location.pathname }} />;
  }
  if (auth.me.must_change_password && location.pathname !== uiRoutes.account) {
    return <Navigate to={uiRoutes.account} replace />;
  }
  return children;
}

/** Only users holding one of ``roles``; others see a "not allowed" page. */
export function RequireRoles({ roles, children }: { roles: readonly Role[]; children: ReactNode }) {
  const auth = useAuth();
  if (!auth.hasAnyRole(roles)) {
    return (
      <section className="space-y-6">
        <PageHeader title="Not allowed" />
        <Card>
          <EmptyState icon={Lock} title="You don't have access">
            Your role doesn&apos;t give you access to this page. Ask an administrator if you need it.
          </EmptyState>
        </Card>
      </section>
    );
  }
  return children;
}
