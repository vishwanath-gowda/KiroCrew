/**
 * The Swarm panel's Files tab: the selected run's shared folder, then each member's
 * own folder under its chosen name, as collapsible trees (newest first). A file
 * opens read-only below the tree: text, JSON and CSV as text, markdown rendered,
 * images shown, other files offered as a download; a preview past the server's cap
 * says so. Each file and folder has Copy path. Nothing here writes or deletes.
 *
 * Calls only `GET .../swarm/files` and `GET .../swarm/file` (path-guarded to the
 * run's own folders on the server). Polls while the run is live; the previous
 * listing stays on screen while a refresh is in flight, so nothing flickers.
 */
import { useState } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { api } from '../../../api/client'
import type { SwarmBoard, SwarmFileEntry, SwarmFolder } from '../../../types/swarm'
import { i18nT } from '../../../i18n/t'
import ErrorNotice from '../../../components/ErrorNotice'
import MarkdownRenderer from '../../../components/MarkdownRenderer'
import { errMessage } from '../../../utils/thunkError'
import { timeAgo } from '../../../utils/timeAgo'
import { copyToClipboard } from '../../../utils/clipboard'

const POLL_MS = 3000

function fmtSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

function CopyPath({ path, testId }: { path: string; testId: string }) {
  const [done, setDone] = useState(false)
  return (
    <button type="button" className="shrink-0 rounded border border-border px-1 text-[10px] text-muted cursor-pointer hover:bg-bg-hover" data-testid={testId}
      title={path} onClick={e => { e.stopPropagation(); void copyToClipboard(path).then(ok => { setDone(ok); if (ok) window.setTimeout(() => setDone(false), 1500) }) }}>
      {done ? i18nT('components.swarmMode.copied') : i18nT('components.swarmMode.copy_path')}
    </button>
  )
}

function Entry({ e, base, depth, open, onOpen, selected }: {
  e: SwarmFileEntry; base: string; depth: number; open: Set<string>; onOpen: (path: string, dir: boolean) => void; selected: string
}) {
  const abs = `${base}/${e.path}`
  const isOpen = open.has(e.path)
  return (
    <li>
      <div className={`flex items-center gap-1 py-0.5 cursor-pointer hover:bg-bg-hover ${selected === e.path ? 'bg-bg-hover' : ''}`}
        style={{ paddingLeft: `${depth * 12}px` }} data-testid={`swarm-file-${e.path}`} onClick={() => onOpen(e.path, e.dir)}>
        <span className="w-3 text-muted">{e.dir ? (isOpen ? '▾' : '▸') : ''}</span>
        <span className={`truncate ${e.dir ? 'font-semibold' : 'font-mono'}`} title={e.path}>{e.name}</span>
        {!e.dir && <span className="ml-auto shrink-0 text-[10px] text-muted">{fmtSize(e.size)}</span>}
        <span className={`${e.dir ? 'ml-auto' : ''} shrink-0 text-[10px] text-muted`}>{timeAgo(e.mtime)}</span>
        <CopyPath path={abs} testId={`swarm-file-copy-${e.path}`} />
      </div>
      {e.dir && isOpen && (
        (e.children?.length ?? 0) === 0
          ? <p className="text-[11px] text-muted" style={{ paddingLeft: `${(depth + 1) * 12 + 16}px` }}>{i18nT('components.swarmMode.folder_empty')}</p>
          : <ul>{e.children!.map(c => <Entry key={c.path} e={c} base={base} depth={depth + 1} open={open} onOpen={onOpen} selected={selected} />)}</ul>
      )}
    </li>
  )
}

function FolderBlock({ title, folder, base, testId, open, toggle, onFile, selected }: {
  title: string; folder: SwarmFolder; base: string; testId: string; open: Set<string>; toggle: (p: string) => void; onFile: (p: string) => void; selected: string
}) {
  const isOpen = open.has(folder.path)
  return (
    <section className="border-b border-border py-1" data-testid={testId}>
      <div className="flex items-center gap-1 cursor-pointer" onClick={() => toggle(folder.path)} data-testid={`${testId}-toggle`}>
        <span className="w-3 text-muted">{isOpen ? '▾' : '▸'}</span>
        <span className="font-semibold">{title}</span>
        <span className="truncate font-mono text-[10px] text-muted" title={folder.abs}>{folder.path}/</span>
        <span className="ml-auto" />
        <CopyPath path={folder.abs} testId={`${testId}-copy`} />
      </div>
      {isOpen && (
        !folder.exists || folder.children.length === 0
          ? <p className="pl-4 text-[11px] text-muted" data-testid={`${testId}-empty`}>{i18nT('components.swarmMode.folder_empty')}</p>
          : <ul>{folder.children.map(c => <Entry key={c.path} e={c} base={base} depth={1} open={open}
              onOpen={(p, dir) => (dir ? toggle(p) : onFile(p))} selected={selected} />)}</ul>
      )}
    </section>
  )
}

function Preview({ root, run, path }: { root: string; run: number | null; path: string }) {
  const q = useQuery({ queryKey: ['swarm-file', root, run, path], queryFn: () => api.swarmFile(root, run, path), retry: false })
  if (q.isError) return <ErrorNotice className="m-2" message={errMessage(q.error)} />
  const f = q.data
  if (!f) return <p className="p-2 text-[12px] text-muted">{i18nT('components.swarmMode.loading')}</p>
  const download = `/api/chat/slots/${encodeURIComponent(root)}/swarm/file?${new URLSearchParams({ ...(run ? { run: String(run) } : {}), path, download: '1' }).toString()}`
  const md = /\.(md|markdown)$/i.test(f.path)
  return (
    <div className="border-t border-border mt-1 pt-1" data-testid="swarm-file-preview">
      <div className="flex items-center gap-2 text-[11px]">
        <span className="font-mono font-semibold truncate" title={f.abs}>{f.path}</span>
        <span className="text-muted shrink-0">{fmtSize(f.size)}</span>
        <span className="ml-auto" />
        <CopyPath path={f.abs} testId="swarm-file-preview-copy" />
        <a className="shrink-0 underline" href={download} download data-testid="swarm-file-download">{i18nT('components.swarmMode.download')}</a>
      </div>
      {f.truncated && <p className="text-[11px] text-warn-text" data-testid="swarm-file-truncated">{i18nT('components.swarmMode.preview_cut', { size: fmtSize(f.cap) })}</p>}
      {f.kind === 'text' && (md
        ? <div className="mt-1 text-[12px]" data-testid="swarm-file-markdown"><MarkdownRenderer content={f.text ?? ''} readOnlyCode /></div>
        : <pre className="mt-1 max-h-96 overflow-auto whitespace-pre-wrap break-words rounded bg-bg-elevated p-2 font-mono text-[11px]" data-testid="swarm-file-text">{f.text}</pre>)}
      {f.kind === 'image' && <img className="mt-1 max-w-full" alt={f.path} src={`data:${f.mime};base64,${f.data}`} data-testid="swarm-file-image" />}
      {f.kind === 'binary' && <p className="mt-1 text-[12px] text-muted" data-testid="swarm-file-binary">{i18nT('components.swarmMode.binary_file')}</p>}
    </div>
  )
}

export default function SwarmFilesTab({ root, b, run }: { root: string; b: SwarmBoard; run: number | null }) {
  const live = ['running', 'verifying', 'budget_reached'].includes(b.state)
  const q = useQuery({
    queryKey: ['swarm-files', root, run], queryFn: () => api.swarmFiles(root, run), retry: false,
    refetchInterval: live ? POLL_MS : false, placeholderData: keepPreviousData,
  })
  const [open, setOpen] = useState<Set<string>>(() => new Set(['shared']))
  const [file, setFile] = useState('')
  const toggle = (p: string) => setOpen(prev => { const next = new Set(prev); if (next.has(p)) next.delete(p); else next.add(p); return next })
  if (q.isError) {
    return <p className="p-3 text-[12px] text-muted" data-testid="swarm-files-none">{i18nT('components.swarmMode.files_none')}</p>
  }
  const d = q.data
  if (!d) return <p className="p-3 text-[12px] text-muted">{i18nT('components.swarmMode.loading')}</p>
  const names = Object.fromEntries((b.slots ?? []).map(s => [s.slot, s.name || s.slot]))
  return (
    <div className="px-3 py-2 text-[12px]" data-testid="swarm-files">
      <FolderBlock title={i18nT('components.swarmMode.shared_folder')} folder={d.shared} base={d.root} testId="swarm-files-shared"
        open={open} toggle={toggle} onFile={setFile} selected={file} />
      {Object.entries(d.members).map(([slot, folder]) => (
        <FolderBlock key={slot} title={names[slot] ?? slot} folder={folder} base={d.root} testId={`swarm-files-member-${slot}`}
          open={open} toggle={toggle} onFile={setFile} selected={file} />
      ))}
      {d.truncated && <p className="text-[11px] text-muted">{i18nT('components.swarmMode.files_truncated')}</p>}
      {file && <Preview key={file} root={root} run={run} path={file} />}
    </div>
  )
}
