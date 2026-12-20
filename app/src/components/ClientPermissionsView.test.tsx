import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { t } from "../copy";
import type { ClientPermissions } from "../types";
import { groupPermissions, PermissionRows } from "./ClientPermissionsView";

function client(id: string, label: string, detected: boolean, family?: string): ClientPermissions {
  return { id, label, detected, family, group: "major", permissions: {
    search: true, read: true, write: false, learn: true, review: true, links: true, reindex: true, status: true,
  } };
}

function render(clients: ClientPermissions[]) {
  return renderToStaticMarkup(<PermissionRows clients={clients} disabled={false} update={() => {}} />);
}

it("groups detected siblings and collapses only the undetected rows with a count", () => {
  const html = render([
    client("codex-vscode", "VS Code", false, "Codex"),
    client("codex-cli", "CLI", true, "Codex"),
    client("codex-app", "App", true, "Codex"),
  ]);
  const [visible, hidden] = html.split('<details class="permission-hidden">');
  expect(visible).toContain(t("permissions.ambiguous"));
  expect(visible.match(/<legend>Codex<\/legend>/gu)).toHaveLength(1);
  expect(visible).toContain("<strong>CLI</strong>");
  expect(visible).toContain("<strong>App</strong>");
  expect(visible).not.toContain("VS Code");
  expect(hidden).toContain(t("permissions.undetected", { count: 1 }));
  expect(hidden).toContain("<legend>Codex</legend>");
  expect(hidden).toContain("<strong>VS Code</strong>");
});

it("keeps legacy clients and shared other permissions without family headings", () => {
  const html = render(groupPermissions([
    client("claude", "Claude Code", true),
    { ...client("legacy", "Legacy", true), group: "other" },
  ]));
  expect(html).toContain("<legend>Claude Code</legend>");
  expect(html).toContain(t("permissions.other"));
  expect(html).not.toContain("Legacy");
  expect(html).not.toContain("<details");
  expect(html).not.toContain(t("permissions.ambiguous"));
});
