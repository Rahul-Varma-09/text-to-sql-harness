import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { createApiClient } from "../../api";
import type { Role } from "../../auth";
import { expectAccessible } from "../../test/axe";
import { testConfig } from "../../test/config";
import { installAuthBackend, renderApp } from "../../test/render";
import { server } from "../../test/server";
import type { ComponentStatus, InfraReport } from "./api";

function component(
  key: string,
  extra: Partial<ComponentStatus> = {},
): ComponentStatus {
  return {
    key,
    name: key,
    kind: "metadata",
    state: "up",
    target: null,
    detail: "",
    latency_ms: 4,
    required: false,
    ...extra,
  };
}

const REPORT: InfraReport = {
  checked_at: "2026-12-10T09:30:00Z",
  timeout_s: 3,
  components: [
    component("metadata", {
      name: "Metadata store",
      target: "127.0.0.1:5432",
      detail: "PostgreSQL 17.2",
      required: true,
    }),
    component("source:dw_ch", {
      name: "Source dw_ch (clickhouse)",
      kind: "source",
      state: "down",
      target: "127.0.0.1:58123",
      detail: "ConnectionError: connection refused",
      latency_ms: 12,
      required: true,
    }),
    component("vectors", {
      name: "Vector store",
      kind: "vectors",
      target: "127.0.0.1:56333",
      detail: "Qdrant 1.17.0",
      required: true,
    }),
    component("cache", {
      name: "Cache",
      kind: "cache",
      detail: "in process (not shared)",
    }),
    component("cube", {
      name: "Cube",
      kind: "semantic",
      state: "not_configured",
      detail: "CUBE_API_URL is empty",
      latency_ms: null,
    }),
    component("llm:small", {
      name: "LLM: small model",
      kind: "llm",
      state: "not_probed",
      detail:
        "LLM_MODE=replay: answers come from recordings, no server is called",
      latency_ms: null,
      required: true,
    }),
    component("llm:frontier", {
      name: "LLM: frontier model",
      kind: "llm",
      target: "llm.test:8081",
      detail: "serving qwen2.5-32b-instruct",
      latency_ms: 40,
      required: true,
    }),
  ],
};

function open(roles: Role[] = ["admin"]) {
  const api = createApiClient(testConfig);
  let calls = 0;
  server.use(
    http.get(`*${api.url("admin", "infra")}`, () => {
      calls += 1;
      return HttpResponse.json(REPORT);
    }),
  );
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("asha@example.in", "correct horse battery", roles));
  renderApp(testConfig, "/infra");
  return { user: userEvent.setup(), calls: () => calls };
}

describe("infra page", () => {
  it("groups components by what they do, each with its state, address and answer", async () => {
    open();
    const data = await screen.findByRole("region", { name: "Data" });
    const metadata = within(data).getByRole("article", {
      name: "Metadata store",
    });
    expect(within(metadata).getByText("Connected")).toBeInTheDocument();
    expect(within(metadata).getByText("127.0.0.1:5432")).toBeInTheDocument();
    expect(within(metadata).getByText("PostgreSQL 17.2")).toBeInTheDocument();
    const source = within(data).getByRole("article", {
      name: "Source dw_ch (clickhouse)",
    });
    expect(within(source).getByText("Unreachable")).toBeInTheDocument();
    expect(
      within(source).getByText("ConnectionError: connection refused"),
    ).toBeInTheDocument();

    const llm = screen.getByRole("region", { name: "Language models" });
    expect(
      within(llm).getByRole("article", { name: "LLM: small model" }),
    ).toHaveTextContent("Not probed");
    expect(
      within(llm).getByRole("article", { name: "LLM: frontier model" }),
    ).toHaveTextContent("serving qwen2.5-32b-instruct");
    expect(
      screen.getByRole("region", { name: "Semantic layer" }),
    ).toHaveTextContent("Not configured");
    expect(
      screen.queryByRole("region", { name: "Background jobs" }),
    ).not.toBeInTheDocument();
    await expectAccessible(document.body);
  });

  it("sums the states and counts the required components down", async () => {
    open();
    await screen.findByRole("region", { name: "Data" });
    const summary = screen.getByRole("group", { name: "Summary" });
    expect(
      within(summary).getByText("Connected").parentElement,
    ).toHaveTextContent("Connected4");
    expect(
      within(summary).getByText("Unreachable").parentElement,
    ).toHaveTextContent("Unreachable11 required");
    expect(
      within(summary).getByText("Not configured").parentElement,
    ).toHaveTextContent("Not configured1");
  });

  it("checks again on request", async () => {
    const { user, calls } = open();
    await screen.findByRole("region", { name: "Data" });
    const before = calls();
    await user.click(screen.getByRole("button", { name: "Check now" }));
    await screen.findByRole("button", { name: "Check now" });
    expect(calls()).toBeGreaterThan(before);
  });

  it("is only in the navigation for admins", async () => {
    const auth = installAuthBackend(testConfig);
    auth.signIn(
      auth.addUser("asha@example.in", "correct horse battery", ["analyst"]),
    );
    renderApp(testConfig, testConfig.uiRoutes.status);
    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(
      within(nav).queryByRole("link", { name: "Infra" }),
    ).not.toBeInTheDocument();
  });
});
