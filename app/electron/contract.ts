import type { CliResponse } from "./types";
import type { JsonCommandResult } from "./commands";

export const permissions = ["search", "read", "write", "learn", "review", "links", "reindex", "status"] as const;
export type Permission = typeof permissions[number];

export const NOTE_BYTES_LIMIT = 2 * 1024 * 1024;
export const CONTRACT_BUFFER_LIMIT = 16 * 1024 * 1024;

export interface ContractFailure {
  ok: false;
  error: string;
  message?: string;
}

export function contractResponse<T extends object>(
  result: JsonCommandResult<T | ContractFailure> | undefined,
  matches: (value: Partial<T>) => boolean,
  fallback: string,
): CliResponse<T> {
  const { value, output } = result ?? {};
  if (!value || typeof value !== "object") return { error: fallback };
  if ("error" in value && typeof value.error === "string") {
    return { error: ("message" in value && value.message) || value.error };
  }
  return output?.code === 0 && matches(value as Partial<T>) ? { ...value as T, error: null } : { error: fallback };
}
