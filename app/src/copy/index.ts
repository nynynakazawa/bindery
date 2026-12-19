import en from "./en.json";
import ja from "./ja.json";

export type CopyKey = keyof typeof en;
export const language = typeof navigator !== "undefined" && navigator.language.toLowerCase().startsWith("ja") ? "ja" : "en";
const copy: Record<string, string> = language === "ja" ? ja : en;

export function t(key: string, values: Record<string, string | number> = {}): string {
  return (Object.hasOwn(copy, key) ? copy[key] : key).replace(/\{(\w+)\}/gu, (match, name: string) =>
    Object.hasOwn(values, name) ? String(values[name]) : match);
}
