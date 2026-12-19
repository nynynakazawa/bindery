import { useEffect, useState } from "react";
import { Chip } from "@mui/material";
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
      else {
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
    {groups.map((client) => <fieldset className="permission-group" key={client.id}>
      <legend>{client.label}</legend>
      {client.group === "major" && <Chip variant="outlined" size="small" label={t(client.detected ? "clients.detected" : "clients.notDetected")} />}
      <div className="permission-grid">
        {permissions.map((permission) => <Toggle key={permission} label={t(`permissions.${permission}`)}
          checked={client.permissions[permission]} disabled={pending || loading}
          onChange={(enabled) => void update({ id: client.id, permission, enabled })} />)}
      </div>
    </fieldset>)}
  </Panel>;
}
