import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { expectAccessible } from "../../test/axe";
import { testConfig } from "../../test/config";
import { skill, skillVersion } from "../../test/governanceBackend";
import { installAuthBackend, installGovernanceBackend, renderApp } from "../../test/render";

const RCA = "root-cause-analysis";

async function skillsTab() {
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("root@example.in", "correct horse battery", ["admin"]));
  const backend = installGovernanceBackend(testConfig);
  backend.skills = [
    skill(RCA, [
      skillVersion("1.1.0", { eval_scores: { accuracy: 0.92 }, eval_run: "agents_v1-replay" }),
      skillVersion("1.0.0", { status: "active", activated_at: "2026-12-04T09:00:00Z", eval_scores: { accuracy: 0.9 } }),
    ]),
    skill("growth-playbooks", [skillVersion("1.0.0", { status: "active", activated_at: "2026-12-04T09:00:00Z" })]),
  ];
  renderApp(testConfig, "/admin");
  const user = userEvent.setup();
  await user.click(await screen.findByRole("tab", { name: "Skills" }));
  const card = await screen.findByRole("region", { name: `Skill ${RCA}` });
  return { backend, user, card };
}

describe("admin: skills", () => {
  it("lists each skill's versions with status, hash and eval scores", async () => {
    const { card } = await skillsTab();
    expect(screen.getByText(/may not score worse than the active version on/)).toBeInTheDocument();
    expect(within(card).getByText("Active: 1.0.0 · in use: root-cause-analysis@1.0.0")).toBeInTheDocument();
    const [, candidate, active, ...rest] = within(within(card).getByRole("table", { name: `${RCA} versions` })).getAllByRole("row");
    expect(rest).toHaveLength(0);
    if (!candidate || !active) throw new Error("expected two versions");
    expect(within(candidate).getByText("candidate")).toBeInTheDocument();
    expect(within(candidate).getByText("0.92")).toBeInTheDocument();
    expect(within(candidate).getByText("agents_v1-replay")).toBeInTheDocument();
    expect(within(active).getByText("active")).toBeInTheDocument();
    // promote is offered for the candidate only; nothing was active before 1.0.0, so no roll back
    expect(within(card).getAllByRole("button", { name: /^Promote/ })).toHaveLength(1);
    expect(within(card).queryByRole("button", { name: "Roll back" })).not.toBeInTheDocument();
    await expectAccessible(card);
  });

  it("reads a version's SKILL.md, rendered or as source", async () => {
    const { user, card } = await skillsTab();
    await user.click(within(card).getByRole("button", { name: `Read ${RCA}@1.1.0` }));
    const preview = await within(card).findByRole("article", { name: `${RCA}@1.1.0 preview` });
    expect(within(preview).getByRole("heading", { name: "Version 1.1.0" })).toBeInTheDocument();
    expect(within(preview).getByText(RCA)).toBeInTheDocument(); // the front matter's name
    await user.click(within(card).getByRole("radio", { name: "Source" }));
    expect(within(card).getByLabelText(`${RCA}@1.1.0 SKILL.md`)).toHaveTextContent("# Version 1.1.0");
    await expectAccessible(card);
  });

  it("keeps Read last in every row, so the buttons line up", async () => {
    const { card } = await skillsTab();
    for (const row of within(card).getAllByRole("row").slice(1)) {
      const buttons = within(row).getAllByRole("button");
      expect(buttons.at(-1)).toHaveAccessibleName(/^Read /);
    }
  });

  it("promotes a candidate with a note, then rolls back", async () => {
    const { backend, user, card } = await skillsTab();
    await user.click(within(card).getByRole("button", { name: `Promote ${RCA}@1.1.0` }));
    const form = within(card).getByRole("form", { name: `Promote ${RCA}@1.1.0` });
    expect(within(form).getByText(`Make ${RCA}@1.1.0 the active version; ${RCA}@1.0.0 is retired.`)).toBeInTheDocument();
    await user.type(within(form).getByLabelText(/^Note/), "better on agents v1");
    await user.click(within(form).getByRole("button", { name: "Promote" }));
    expect(await within(card).findByText(`Active: 1.1.0 · in use: ${RCA}@1.1.0`)).toBeInTheDocument();
    expect(backend.skillChanges).toEqual([
      { name: RCA, action: "promote", body: { version: "1.1.0", note: "better on agents v1", force: false } },
    ]);
    await user.click(within(card).getByRole("button", { name: "Roll back" }));
    const rollback = within(card).getByRole("form", { name: `Roll back ${RCA}@1.1.0` });
    await user.click(within(rollback).getByRole("button", { name: "Roll back" }));
    expect(await within(card).findByText(`Active: 1.0.0 · in use: ${RCA}@1.0.0`)).toBeInTheDocument();
    expect(within(card).getByText("rolled back")).toBeInTheDocument();
  });

  it("shows why a promotion is refused, and forcing needs a note", async () => {
    const { backend, user } = await skillsTab();
    const growth = screen.getByRole("region", { name: "Skill growth-playbooks" });
    backend.skills = backend.skills.map((s) =>
      s.name === "growth-playbooks"
        ? skill(s.name, [skillVersion("1.1.0"), ...s.versions])
        : s,
    );
    // the tab reads the registry once; reopen it to see the new candidate
    await user.click(screen.getByRole("tab", { name: /^People/ }));
    await user.click(screen.getByRole("tab", { name: "Skills" }));
    const card = await screen.findByRole("region", { name: "Skill growth-playbooks" });
    expect(growth).not.toBeInTheDocument();
    await user.click(await within(card).findByRole("button", { name: "Promote growth-playbooks@1.1.0" }));
    const form = within(card).getByRole("form", { name: "Promote growth-playbooks@1.1.0" });
    await user.click(within(form).getByRole("button", { name: "Promote" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("has no eval scores");
    await user.click(within(form).getByRole("checkbox", { name: /Promote even if it scores worse on accuracy/ }));
    expect(within(form).getByRole("button", { name: "Promote" })).toBeDisabled(); // a note first
    await user.type(within(form).getByLabelText(/^Note/), "hotfix for a bad prompt");
    await user.click(within(form).getByRole("button", { name: "Promote" }));
    expect(await within(card).findByText("Active: 1.1.0 · in use: growth-playbooks@1.1.0")).toBeInTheDocument();
    expect(backend.skillChanges.at(-1)).toEqual({
      name: "growth-playbooks",
      action: "promote",
      body: { version: "1.1.0", note: "hotfix for a bad prompt", force: true },
    });
  });

  it("withdraws a candidate", async () => {
    const { backend, user, card } = await skillsTab();
    await user.click(within(card).getByRole("button", { name: `Withdraw ${RCA}@1.1.0` }));
    const form = within(card).getByRole("form", { name: `Withdraw ${RCA}@1.1.0` });
    await user.click(within(form).getByRole("button", { name: "Withdraw" }));
    expect(await within(card).findByText("withdrawn")).toBeInTheDocument();
    expect(backend.skillChanges).toEqual([{ name: RCA, action: "withdraw", body: { version: "1.1.0", note: "" } }]);
    expect(within(card).queryByRole("button", { name: /^Promote/ })).not.toBeInTheDocument();
  });
});
