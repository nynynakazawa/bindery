import { useEffect, useState } from "react";
import { permissions } from "../../electron/contract";
import { t } from "../copy";
import { useDashboardData } from "../lib/dashboardData";
import type { ClientPermissions, PermissionChange } from "../types";
import { LoadingRows, Panel, Problem } from "./DashboardParts";
import { Toggle } from "./Toggle";

export function groupPermissions(clients: ClientPermissions[]): ClientPermissions[] {
  const other = clients.filter((client) => client.group === "other");
  const shared = other.find((client) => client.id === "other") ?? other[0];
  return [
    ...clients.filter((client) => client.group === "major"),
    {
      id: "other",
      label: t("permissions.other"),
      group: "other",
      detected: other.some((client) => client.detected),
      permissions: shared?.permissions ?? Object.fromEntries(permissions.map((permission) => [permission, true])) as ClientPermissions["permissions"],
    },
  ];
}

export function ClientPermissionsView() {
  const api = window.bindery;
  const { data, refresh, replace, loading, error } = useDashboardData(api.listClientPermissions);
  const [pending, setPending] = useState(false);
  const [saveError, setSaveError] = useState<string>();

  useEffect(() => { void refresh(); }, [refresh]);

  async function update(change: PermissionChange) {
    if (pending || data?.error !== null) return;
    setPending(true);
    setSaveError(undefined);
    try {
      const updated = await api.setClientPermission(change);
      if (updated.error !== null) setSaveError(updated.error);
      else if (updated.id === "other" && data.clients.some((client) => client.family)) {
        await refresh(true);
      } else {
        const matchesUpdatedGroup = (client: ClientPermissions) =>
          updated.id === "other" ? client.group === "other" : client.id === updated.id;
        const clients = data.clients.some(matchesUpdatedGroup)
          ? data.clients : groupPermissions(data.clients);
        replace({ error: null, clients: clients.map((client) =>
          matchesUpdatedGroup(client)
            ? { ...client, permissions: { ...client.permissions, [updated.permission]: updated.value } }
            : client) });
      }
    } catch (reason) {
      setSaveError(reason instanceof Error ? reason.message : t("permissions.saveFailed"));
    } finally {
      setPending(false);
    }
  }

  const groups = data?.error === null ? groupPermissions(data.clients) : [];
  return <Panel title={t("permissions.title")}>
    {error && <Problem title={t("permissions.loadFailed")} detail={error} retry={() => void refresh(true)} />}
    {saveError && <Problem title={t("permissions.saveFailed")} detail={saveError} />}
    {loading && <LoadingRows count={3} />}
    {data?.error === null && <PermissionRows clients={groups} disabled={pending || loading} update={update} />}
  </Panel>;
}

export function PermissionRows({ clients, disabled, update }: {
  clients: ClientPermissions[];
  disabled: boolean;
  update: (change: PermissionChange) => void;
}) {
  function renderFamilies(rows: ClientPermissions[]) {
    const families = new Map<string, ClientPermissions[]>();
    for (const client of rows) {
      const key = client.family ? `family:${client.family}` : client.id;
      const members = families.get(key) ?? [];
      members.push(client);
      families.set(key, members);
    }
    return Array.from(families, ([key, members]) => (
      <fieldset className="permission-group" key={key}>
        <legend>{members[0].family || members[0].label}</legend>
        {members.map((client) => (
          <div className="permission-row" key={client.id} role="group" aria-label={client.label}>
            {client.family && <strong>{client.label}</strong>}
            <div className="permission-grid">
              {permissions.map((permission) => <Toggle key={permission} label={t(`permissions.${permission}`)}
                checked={client.permissions[permission]} disabled={disabled}
                onChange={(enabled) => update({ id: client.id, permission, enabled })} />)}
            </div>
          </div>
        ))}
      </fieldset>
    ));
  }

  const undetected = clients.filter((client) => !client.detected);
  return <>
    {clients.some((client) => client.family) && <p className="permission-note">{t("permissions.ambiguous")}</p>}
    {clients.some((client) => client.detected) && <strong>{t("clients.detected")}</strong>}
    {renderFamilies(clients.filter((client) => client.detected))}
    {undetected.length > 0 && <details className="permission-hidden">
      <summary>{t("permissions.undetected", { count: undetected.length })}</summary>
      {renderFamilies(undetected)}
    </details>}
  </>;
}
