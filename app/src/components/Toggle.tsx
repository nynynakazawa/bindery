import { FormControlLabel, Switch } from "@mui/material";

export function Toggle({ label, checked, disabled, onChange }: {
  label: string; checked: boolean; disabled?: boolean; onChange: (enabled: boolean) => void;
}) {
  return <FormControlLabel label={label} labelPlacement="start" className="setting-toggle"
    control={<Switch checked={checked} disabled={disabled} onChange={(_, enabled) => onChange(enabled)}
      slotProps={{ input: { role: "switch" } }} />} />;
}
