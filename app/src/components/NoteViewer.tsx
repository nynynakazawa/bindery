import { Button, Dialog, DialogActions, DialogContent, DialogTitle, IconButton, Tooltip } from "@mui/material";
import ArrowBackOutlined from "@mui/icons-material/ArrowBackOutlined";
import ArrowForwardOutlined from "@mui/icons-material/ArrowForwardOutlined";
import CloseOutlined from "@mui/icons-material/CloseOutlined";
import FolderOpenOutlined from "@mui/icons-material/FolderOpenOutlined";
import OpenInNewOutlined from "@mui/icons-material/OpenInNewOutlined";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { t } from "../copy";
import { findNoteHeading, renderNoteMarkdown } from "../lib/markdown";
import type { NoteLink, NoteLocation } from "../lib/noteLinks";
import { NOTE_BYTES_LIMIT } from "../../electron/contract";
import { splitNoteContent } from "../lib/noteContent";
import type { NoteDocument, NoteResponse } from "../types";
import { dateTime, Empty, LoadingRows, Problem, TagList } from "./DashboardParts";

export function NoteMetadata({ note }: { note: NoteDocument }) {
  const { frontmatter } = splitNoteContent(note.content);
  const items = [
    [t("index.project"), frontmatter.get("project")],
    [t("index.tier"), frontmatter.get("tier")],
    [t("index.updated"), dateTime(note.updated_at)],
  ].filter(([, value]) => value);
  const hidden = ["title", "project", "tier", "tags", "mtime"];
  const extra = [...frontmatter].filter(([key]) => !hidden.includes(key));
  return <details className="note-meta" open>
    <summary>{t("note.meta")}</summary>
    <dl className="key-values">
      {items.map(([label, value]) => <div className="meta-pair" key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
      {note.tags.length > 0 && <div className="meta-pair"><dt>{t("index.tags")}</dt><dd><TagList tags={note.tags} /></dd></div>}
      {extra.map(([label, value]) => <div className="meta-pair" key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
    </dl>
  </details>;
}

export function NoteViewer({ location, paths, open, close, back, forward, run, onEditorState, onSaved }: {
  location: NoteLocation; paths: string[]; open: (note: NoteLocation) => void; close: () => void;
  back: (() => void) | undefined; forward: (() => void) | undefined;
  run: (action: () => Promise<void>) => Promise<void>;
  onEditorState: (dirty: boolean, busy: boolean) => void;
  onSaved: () => void;
}) {
  const [response, setResponse] = useState<NoteResponse>();
  const [external, setExternal] = useState<string>();
  const [draft, setDraft] = useState<{ base: string; text: string }>();
  const [busy, setBusy] = useState(false);
  const [saveError, setSaveError] = useState<string>();
  const sequence = useRef(0);
  const saving = useRef(false);
  const body = useRef<HTMLDivElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const { path, heading } = location;
  const note = response?.error === null ? response : undefined;
  const isOpen = Boolean(note);
  const editing = draft !== undefined;
  const dirty = draft !== undefined && draft.text !== draft.base;
  const changedOnDisk = draft !== undefined && note !== undefined && draft.base !== note.content;
  const oversized = draft !== undefined && new TextEncoder().encode(draft.text).length > NOTE_BYTES_LIMIT;

  const refresh = useCallback(async () => {
    const request = ++sequence.current;
    let result: NoteResponse;
    try { result = await window.bindery.readNote(path); }
    catch (error) { result = { error: error instanceof Error ? error.message : String(error) }; }
    if (sequence.current === request) setResponse(result);
    return result;
  }, [path]);

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeButton.current?.focus({ preventScroll: true });
    return () => previous?.focus({ preventScroll: true });
  }, []);

  useEffect(() => {
    void refresh();
    return () => { sequence.current += 1; };
  }, [refresh]);

  useEffect(() => {
    if (!isOpen) return;
    const timer = setInterval(() => { if (!saving.current) void refresh(); }, 10_000);
    return () => clearInterval(timer);
  }, [isOpen, refresh]);

  useEffect(() => {
    onEditorState(dirty, busy);
    return () => onEditorState(false, false);
  }, [dirty, busy, onEditorState]);

  async function save() {
    if (!draft || !dirty || !note || note.lease || changedOnDisk || oversized || saving.current) return;
    saving.current = true;
    setBusy(true);
    setSaveError(undefined);
    try {
      const latest = await refresh();
      if (latest.error !== null) {
        setSaveError(latest.error);
        return;
      }
      if (latest.lease || latest.content !== draft.base) return;
      const result = await window.bindery.writeNote({ path, content: draft.text });
      if (!result.ok) {
        if (result.lease) setResponse({ ...latest, lease: result.lease });
        else if (result.error === "lease_held") setSaveError(t("note.leasePending"));
        else setSaveError(result.error);
        return;
      }
      setDraft(undefined);
      await refresh();
      onSaved();
    } catch (error) {
      setSaveError(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
      saving.current = false;
    }
  }

  useEffect(() => {
    function keydown(event: KeyboardEvent) {
      if (event.key !== "Escape" || external || event.defaultPrevented) return;
      event.preventDefault();
      close();
    }
    document.addEventListener("keydown", keydown);
    return () => document.removeEventListener("keydown", keydown);
  }, [external, close]);

  const content = note?.content;
  const preview = useMemo(() => content ? splitNoteContent(content).body : "", [content]);
  const markdown = useMemo(() => {
    if (!preview) return null;
    const follow = (link: NoteLink) => link.kind === "external" ? setExternal(link.url) : open(link.location);
    return renderNoteMarkdown(preview, path, paths, follow);
  }, [preview, open, path, paths]);

  useEffect(() => {
    const container = body.current;
    if (!container) return;
    container.scrollTop = 0;
    if (!preview || !heading || editing) return;
    const headings = [...container.querySelectorAll<HTMLElement>("[data-heading]")];
    const match = findNoteHeading(headings, heading);
    if (!match) return;
    container.scrollTop = match.getBoundingClientRect().top - container.getBoundingClientRect().top - 16;
    match.classList.add("heading-target");
    return () => match.classList.remove("heading-target");
  }, [heading, preview, path, editing]);

  const viewerError = response?.error;
  const notFound = !response?.canReveal && viewerError && /not found|does not exist|no such file|見つかりません/iu.test(viewerError);
  return <>
    <aside className="note-viewer" aria-label={t("note.viewer")}>
      <div className="viewer-toolbar">
        <Tooltip title={t("common.back")}><span><IconButton size="small" aria-label={t("common.back")} disabled={!back} onClick={back}><ArrowBackOutlined /></IconButton></span></Tooltip>
        <Tooltip title={t("note.forward")}><span><IconButton size="small" aria-label={t("note.forward")} disabled={!forward} onClick={forward}><ArrowForwardOutlined /></IconButton></span></Tooltip>
        <span className="mono ellipsis" title={path}>{path}</span>
        <Tooltip title={t("common.close")}><IconButton ref={closeButton} size="small" aria-label={t("common.close")} onClick={close}><CloseOutlined /></IconButton></Tooltip>
      </div>
      <div className="viewer-actions">
        {(!response || note) && <Button color="inherit" variant="outlined" size="small" disabled={!note} startIcon={<OpenInNewOutlined />}
          onClick={() => void run(() => window.bindery.openInObsidian(path))}>{t("actions.obsidian")}</Button>}
        {(!response || note || response.canReveal) && <Button color="inherit" variant="outlined" size="small" disabled={!note && !response?.canReveal}
          startIcon={<FolderOpenOutlined />} onClick={() => void run(() => window.bindery.revealInFinder(path))}>{t("actions.reveal")}</Button>}
        {draft ? <>
          <Button color="inherit" size="small" disabled={busy} onClick={() => {
            if (!dirty || window.confirm(t("note.discard"))) { setDraft(undefined); setSaveError(undefined); }
          }}>{t("common.cancel")}</Button>
          <Button variant="contained" size="small" disabled={!dirty || busy || !note || Boolean(note.lease) || changedOnDisk || oversized}
            onClick={() => void save()}>{t(busy ? "note.saving" : "note.save")}</Button>
        </> : note && <Button color="inherit" variant="outlined" size="small" disabled={Boolean(note.lease)}
          onClick={() => { setSaveError(undefined); setDraft({ base: note.content, text: note.content }); }}>{t("note.edit")}</Button>}
      </div>
      <div className="viewer-body" ref={body}>
        {note?.lease && <div className="notice warning" role="status">{t("note.lease", {
          holder: note.lease.holder, time: dateTime(note.lease.expires_at),
        })}</div>}
        {changedOnDisk && <Problem title={t("note.changedOnDisk")} />}
        {oversized && <Problem title={t("note.tooLarge")} />}
        {saveError && <Problem title={t("note.saveFailed")} detail={saveError} />}
        {!response && <LoadingRows count={7} />}
        {viewerError && <Problem title={t(notFound ? "note.notFound" : "note.readError")} detail={notFound ? undefined : viewerError}
          retry={/\.md$/iu.test(path) ? () => void refresh() : undefined} />}
        {draft ? <textarea className="note-editor mono" aria-label={t("note.markdown")} spellCheck={false}
          readOnly={busy || !note || Boolean(note.lease)} value={draft.text}
          onChange={(event) => setDraft({ ...draft, text: event.target.value })} />
          : note && <><NoteMetadata note={note} />{preview.trim() ? <article className="markdown-body">{markdown}</article> : <Empty>{t("note.empty")}</Empty>}</>}
      </div>
    </aside>
    <Dialog open={Boolean(external)} onClose={() => setExternal(undefined)} slotProps={{ paper: { className: "external-dialog" } }}>
      <DialogTitle>{t("note.externalTitle")}</DialogTitle>
      <DialogContent><p className="external-url mono" title={external}>{external}</p></DialogContent>
      <DialogActions>
        <Button color="inherit" onClick={() => setExternal(undefined)} autoFocus>{t("common.cancel")}</Button>
        <Button variant="contained" onClick={() => {
          const url = external;
          setExternal(undefined);
          if (url) void run(() => window.bindery.openExternal(url));
        }}>{t("note.externalAction")}</Button>
      </DialogActions>
    </Dialog>
  </>;
}
