import { useMemo, useState } from "react";
import { Button, Checkbox, MenuItem, Select, Skeleton, TextField } from "@mui/material";
import { t } from "../copy";
import type { ListState } from "../lib/dashboardData";
import type { NoteLocation } from "../lib/noteLinks";
import type { NoteSummary, NotesData } from "../types";
import { dateTime, Empty, LoadingRows, number, Problem, TagList } from "./DashboardParts";
import { DashboardTable, type Column } from "./DashboardTable";

type Sortable = "title" | "path" | "updated_at" | "tags" | "passages" | "embedded";
const columns: Column<Sortable>[] = [
  { key: "title", label: t("index.title"), width: 220 },
  { key: "path", label: t("index.path"), width: 148 },
  { key: "updated_at", label: t("index.updated"), width: 116 },
  { key: "tags", label: t("index.tags"), width: 106 },
  { key: "passages", label: t("index.chunks"), width: 86, numeric: true },
  { key: "embedded", label: t("index.embedding"), width: 126, numeric: true },
];
const PAGE_SIZE = 100;
const emptyNotes: NoteSummary[] = [];
const noteTitle = (note: NoteSummary) => note.title || note.path.split("/").at(-1) || note.path;

function embeddingState(note: NoteSummary) {
  if (!note.passages || !note.embedded) return "none";
  return note.embedded >= note.passages ? "complete" : "partial";
}

function sortValue(note: NoteSummary, key: Sortable) {
  if (key === "title") return noteTitle(note);
  if (key === "tags") return note.tags.join(", ");
  if (key === "embedded") return note.passages ? note.embedded / note.passages : 0;
  return note[key];
}

export function IndexView({ source, activePath, open }: {
  source: ListState<NotesData>; activePath?: string; open: (note: NoteLocation) => void;
}) {
  const [query, setQuery] = useState("");
  const [tags, setTags] = useState<string[]>([]);
  const [embedding, setEmbedding] = useState<"all" | ReturnType<typeof embeddingState>>("all");
  const [limit, setLimit] = useState(PAGE_SIZE);
  const [sort, setSort] = useState<{ key: Sortable; direction: "asc" | "desc" }>({ key: "updated_at", direction: "desc" });
  const notes = source.data?.notes ?? emptyNotes;
  const summary = useMemo(() => {
    const totals = { passages: 0, embedded: 0 };
    const counts = new Map<string, number>();
    for (const note of notes) {
      totals.passages += note.passages;
      totals.embedded += note.embedded;
      for (const tag of new Set(note.tags)) counts.set(tag, (counts.get(tag) ?? 0) + 1);
    }
    for (const tag of tags) if (!counts.has(tag)) counts.set(tag, 0);
    return { totals, tagCounts: [...counts.entries()].sort(([a], [b]) => a.localeCompare(b)) };
  }, [notes, tags]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase();
    const factor = sort.direction === "asc" ? 1 : -1;
    return notes.filter((note) => (embedding === "all" || embeddingState(note) === embedding) &&
      (!needle || noteTitle(note).toLocaleLowerCase().includes(needle) || note.path.toLocaleLowerCase().includes(needle)) &&
      tags.every((tag) => note.tags.includes(tag))).sort((a, b) => {
      const first = sortValue(a, sort.key);
      const second = sortValue(b, sort.key);
      const order = typeof first === "number" && typeof second === "number" ? first - second :
        String(first).localeCompare(String(second), undefined, { numeric: true });
      return order * factor || a.path.localeCompare(b.path);
    });
  }, [notes, embedding, query, tags, sort]);

  function clear() {
    setEmbedding("all");
    setQuery("");
    setTags([]);
    setLimit(PAGE_SIZE);
  }

  function cell(note: NoteSummary, key: Sortable) {
    switch (key) {
      case "tags": return <TagList tags={note.tags} limit={2} />;
      case "title": return <strong className="ellipsis" title={noteTitle(note)}>{noteTitle(note)}</strong>;
      case "path": return <span className="mono ellipsis" title={note.path}>{note.path}</span>;
      case "updated_at": return <time dateTime={note.updated_at} title={dateTime(note.updated_at)} className="mono">{dateTime(note.updated_at, "short")}</time>;
      case "passages": return number(note.passages);
      case "embedded": return <span title={t(`index.embedding.${embeddingState(note)}`)}>{number(note.embedded)} / {number(note.passages)}</span>;
    }
  }

  return <div className="section-stack index-view">
    {source.error && <Problem title={t("overview.indexError")} detail={source.error} retry={() => void source.refresh(true)} />}
    <div className="index-metrics">
      {([
        ["vault.notes", notes.length], ["index.chunks", summary.totals.passages], ["vault.embedded", summary.totals.embedded],
      ] as const).map(([label, value]) => <div className="panel index-metric" key={label}>
        <span className="meta">{t(label)}</span>{!source.data && source.loading ? <Skeleton width={56} /> : <strong>{number(source.data ? value : null)}</strong>}
      </div>)}
    </div>
    <div className="index-filters">
      <TextField value={query} placeholder={t("index.filter")} onChange={(event) => { setQuery(event.target.value); setLimit(PAGE_SIZE); }}
        slotProps={{ htmlInput: { "aria-label": t("index.filter") } }} />
      <Select size="small" multiple displayEmpty value={tags} inputProps={{ "aria-label": t("index.tags") }} onChange={(event) => {
        const value = event.target.value;
        setTags(typeof value === "string" ? [value] : value);
        setLimit(PAGE_SIZE);
      }} renderValue={(selected) => selected.length ? t("index.selectedTags", { count: selected.length }) : t("index.tags")}>
        {summary.tagCounts.map(([tag, count]) => <MenuItem key={tag} value={tag}><Checkbox checked={tags.includes(tag)} size="small" />{tag} ({number(count)})</MenuItem>)}
      </Select>
      <Select size="small" value={embedding} inputProps={{ "aria-label": t("index.embedding") }}
        onChange={(event) => { setEmbedding(event.target.value); setLimit(PAGE_SIZE); }}>
        {(["all", "complete", "partial", "none"] as const).map((state) => <MenuItem value={state} key={state}>{t(`index.embedding.${state}`)}</MenuItem>)}
      </Select>
      {(query || embedding !== "all" || tags.length > 0) && <Button color="inherit" onClick={clear}>{t("common.clear")}</Button>}
    </div>
    <section className="panel index-table" aria-label={t("nav.index")}>
      <DashboardTable label={t("nav.index")} columns={columns} rows={filtered.slice(0, limit)} rowKey={(note) => note.path}
        selected={activePath} open={(note) => open({ path: note.path })} render={cell} sort={sort}
        onSort={(key) => {
          setSort((current) => ({ key, direction: current.key === key && current.direction === "asc" ? "desc" : "asc" }));
          setLimit(PAGE_SIZE);
        }} />
      {!source.data && source.loading && <LoadingRows count={8} />}
      {source.data && !filtered.length && <Empty>{t(notes.length ? "index.noMatches" : "index.noNotes")}{notes.length > 0 &&
        <Button color="inherit" onClick={clear}>{t("common.clear")}</Button>}</Empty>}
      {Boolean(filtered.length) && <div className="table-footer">
        <span className="meta">{t("common.visibleCount", { shown: number(Math.min(filtered.length, limit)), total: number(filtered.length) })}</span>
        {limit < filtered.length && <Button color="inherit" onClick={() => setLimit(limit + PAGE_SIZE)}>{t("common.more")}</Button>}
      </div>}
    </section>
  </div>;
}
