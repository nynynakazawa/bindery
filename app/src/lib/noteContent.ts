export function splitNoteContent(content: string) {
  const lines = content.split(/\r?\n/u);
  const end = lines[0].trim() === "---" ? lines.findIndex((line, index) => index > 0 && line.trim() === "---") : -1;
  const frontmatter = new Map<string, string>();
  if (end < 0) return { frontmatter, body: content };
  for (const line of lines.slice(1, end)) {
    const separator = line.indexOf(":");
    if (separator > 0) frontmatter.set(line.slice(0, separator).trim(), line.slice(separator + 1).trim().replace(/^["']|["']$/gu, ""));
  }
  return { frontmatter, body: lines.slice(end + 1).join("\n") };
}
