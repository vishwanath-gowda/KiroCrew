/**
 * Who wrote a Swarm board message, for the Activity tab: the role label and a
 * stable per-author color accent. The color follows light and dark (it is mixed
 * toward the theme's text color), and it never stands alone: the name and role
 * stay as text beside it.
 */
import type { SwarmBoard } from '../../../types/swarm'

export type SwarmAuthorRole = 'facilitator' | 'member' | 'checker' | 'worker' | 'person'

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

/** The golden angle: successive slots land far apart on the hue wheel, so m3 and
 *  m4 (or m4 and m14) never look alike, and 26 members still get 26 hues. */
const GOLDEN_ANGLE = 137.508

/** The hue (degrees) for writer *id*: a numbered slot (m1, m2, c1) walks the
 *  wheel by the golden angle, checkers offset from members; any other id is hashed. */
export function hueFor(id: string): number {
  const m = /^([a-z]+?)(\d+)$/.exec(id)
  let i: number
  if (m) i = Number(m[2]) - 1 + (m[1] === 'c' ? 0.5 : m[1] === 'm' ? 0 : 0.25)
  else { i = 0; for (const ch of id) i = (i * 31 + ch.charCodeAt(0)) >>> 0 }
  return Math.round(((i * GOLDEN_ANGLE) % 360 + 360) % 360)
}

/**
 * The accent color for writer *id*, as a CSS color: the same id always gets the
 * same one. The person keeps the theme accent and the facilitator a muted tone;
 * everyone else gets a hue (`hueFor`) mixed toward the theme's text color, so it
 * reads on light and dark palettes alike.
 */
export function accentFor(id: string): string {
  if (id === 'person') return 'var(--accent)'
  if (FACILITATOR_IDS.has(id)) return 'var(--muted-strong)'
  return `color-mix(in oklab, oklch(0.66 0.17 ${hueFor(id)}) 78%, var(--text))`
}

/** The first *max* names of *names*, and how many more there are. */
export function capNames(names: string[], max = 6): { shown: string[]; more: number } {
  return { shown: names.slice(0, max), more: Math.max(0, names.length - max) }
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
