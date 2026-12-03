import { Navigate, Outlet, type RouteObject } from "react-router";

import { AccountPage, LoginPage, RequireAuth, RequireRoles } from "../auth";
import type { RuntimeConfig } from "../config";
import { enabledFeatures } from "./features";
import { Layout } from "./Layout";
import { NotFound, RouteError, StatusPage } from "./pages";

/**
 * Routes come from the runtime config: the login page is public; everything else needs a
 * signed-in user, and each enabled feature also needs one of its roles.
 */
export function buildRoutes(config: RuntimeConfig): RouteObject[] {
  const { uiRoutes } = config;
  return [
    {
      path: "/",
      element: <Outlet />,
      errorElement: <RouteError />,
      children: [
        { path: uiRoutes.login, element: <LoginPage /> },
        {
          element: (
            <RequireAuth>
              <Layout />
            </RequireAuth>
          ),
          children: [
            // Home is chat when it is enabled (everyone may use it), else the status page.
            {
              index: true,
              element: (
                <Navigate
                  to={config.ui.features.includes("chat") ? uiRoutes.chat : uiRoutes.status}
                  replace
                />
              ),
            },
            { path: uiRoutes.status, element: <StatusPage /> },
            { path: uiRoutes.account, element: <AccountPage /> },
            ...enabledFeatures(config).map(({ key, roles, Page }) => ({
              path: uiRoutes[key],
              element: (
                <RequireRoles roles={roles}>
                  <Page />
                </RequireRoles>
              ),
            })),
            { path: "*", element: <NotFound /> },
          ],
        },
      ],
    },
  ];
}
