/**
 * Who wrote a Swarm board message, for the Activity tab: the role label and a
 * stable per-author color accent. The color is a theme variable only, so it
 * follows light and dark, and it never stands alone: the name and role stay
 * as text beside it.
 */
import type { SwarmBoard } from '../../../types/swarm'

export type SwarmAuthorRole = 'facilitator' | 'member' | 'checker' | 'worker' | 'person'

/** Theme variables an author's accent is picked from (each set in every palette). */
export const AUTHOR_ACCENTS: readonly string[] = [
  '--info', '--ok', '--warn', '--clarify', '--aim', '--json-key', '--json-num', '--json-str', '--danger', '--diff-hunk-text',
]

const FACILITATOR_IDS = new Set(['facilitator', 'orchestrator', 'kiro-crew'])

/** The writer id a message was posted as: its `slot`, else what `who` says. */
export function authorId(p: { who: string; slot?: string }): string {
  return p.slot || p.who
}

/** The role of the writer *id* on board *b*: its slot row's role, else what the id itself names. */
export function roleOf(id: string, b: Pick<SwarmBoard, 'slots' | 'runs'>): SwarmAuthorRole {
  if (id === 'person') return 'person'
  if (FACILITATOR_IDS.has(id)) return 'facilitator'
  const row = (b.slots ?? []).find(s => s.slot === id || s.name === id)
    ?? (b.runs ?? []).flatMap(r => r.members ?? []).find(m => m.slot === id || m.name === id)
  if (row) return row.role === 'checker' ? 'checker' : 'member'
  return 'worker'
}

/**
 * The accent variable for writer *id*: the same id always gets the same one.
 * A numbered slot (m1, m2, c1) walks the list in order so a small swarm's
 * members never share a color; any other id is hashed.
 */
export function accentFor(id: string): string {
  if (id === 'person') return '--accent'
  if (FACILITATOR_IDS.has(id)) return '--muted-strong'
  const m = /^([a-z]+?)(\d+)$/.exec(id)
  let i: number
  if (m) i = Number(m[2]) - 1 + (m[1] === 'c' ? 5 : 0)
  else { i = 0; for (const ch of id) i = (i * 31 + ch.charCodeAt(0)) >>> 0 }
  return AUTHOR_ACCENTS[((i % AUTHOR_ACCENTS.length) + AUTHOR_ACCENTS.length) % AUTHOR_ACCENTS.length]
}

/** Consecutive messages from one author, grouped under one header. */
export function groupByAuthor<T extends { who: string; slot?: string }>(posts: T[]): { id: string; posts: T[] }[] {
  const out: { id: string; posts: T[] }[] = []
  for (const p of posts) {
    const id = authorId(p)
    const last = out[out.length - 1]
    if (last && last.id === id) last.posts.push(p)
    else out.push({ id, posts: [p] })
  }
  return out
}
