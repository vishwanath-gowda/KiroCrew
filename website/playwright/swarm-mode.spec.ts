import { test, expect, type BrowserContext, type Page, type Locator } from '@playwright/test'
import { MEMBER_NAMES, dispatchStandInWorker, writeRunFiles, facilitatorStart, facilitatorStartRaw, facilitatorStatusRaw, joinWhenDispatched, memberPost, memberRead, postAsOpenChecker } from './helpers/swarmBoardDrive'

/**
 * Swarm mode in the browser: the steps of SWARM-MODE-RUN.md section 1 for free mode
 * and research mode, each checked on the page by test id or role.
 *
 * Runs against a gateway with the `swarm_mode` Feature Preview and
 * `agent.session_control` on, normally a STUB copy (`STUB=1 ./run-swarm-dev.sh`):
 * members then run the fake ACP backend and never call the swarm tools, so the
 * board writes an agent would make go through `helpers/swarmBoardDrive.ts`, the
 * same member and facilitator routes the `kirocrew-swarm-board` MCP server calls.
 * Only those writes go around the page; every check of what the person sees reads
 * the page.
 *
 * Opt-in (@swarm-mode, PLAYWRIGHT_RUN_SWARM_MODE=1): the shared gateway has no
 * Swarm preview. SWARM_E2E_HOME names the gateway's data home for the drive.
 * SWARM_E2E_SANDBOX_OVERRIDE=1 answers /api/kiro-prerequisite as ready, for a
 * gateway started inside an agent sandbox whose own answer would put the whole
 * dashboard behind the sandbox gate; from the owner's terminal it is not needed.
 */

const NEW_CHAT_NAME = 'New chat session'
const RUN_TIMEOUT_MS = 240_000
const STATE_WAIT = { timeout: 30_000 }

/** Stop asks first: press Stop, then confirm it in the dialog that names the run. */
async function stopRun(page: Page) {
  await page.getByTestId('swarm-stop').click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: 'Stop' }).click()
}

async function sandboxOverride(page: Page) {
  if (process.env.SWARM_E2E_SANDBOX_OVERRIDE !== '1') return
  await page.route('**/api/kiro-prerequisite*', async route => {
    const r = await route.fetch()
    const j = await r.json()
    Object.assign(j, { ready: true, authenticated: true, initial_setup_complete: true, sandbox_unavailable: false, sandbox_backend_available: true })
    await route.fulfill({ response: r, json: j })
  })
}

function composer(page: Page): Locator {
  return page.locator('textarea[data-composer-input]')
}

/** The first visit to a fresh home may show the import wizard. */
async function skipImportWizard(page: Page) {
  const skip = page.getByRole('button', { name: /Skip all/i })
  for (let i = 0; i < 3; i++) {
    if (!(await skip.isVisible().catch(() => false))) return
    await skip.click()
  }
}

/** A blank plain chat opened through the page's own New control; returns its key. */
async function newChatFromSidebar(page: Page): Promise<string> {
  // New makes a chat, or keeps the current one when it is already a blank new chat.
  // Until a made chat is active the old one stays on screen, and a chip pressed then
  // acts on the old chat (both chips do), so wait for the new one.
  const created = page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/chat/slots', { timeout: 5_000 })
    .then(async r => (await r.json() as { key: string }).key).catch(() => null)
  await page.getByRole('button', { name: NEW_CHAT_NAME, exact: true }).first().click()
  const key = await created
  if (key) await expect(page).toHaveURL(url => url.searchParams.get('sid') === key, { timeout: 15_000 })
  await expect(composer(page)).toBeVisible()
  await expect(composer(page)).toHaveValue('')
  return new URL(page.url()).searchParams.get('sid')!
}

/** A new plain chat made over the slots route with the body the page's New sends, and opened. */
async function openNewChat(page: Page): Promise<string> {
  await page.goto('/chat', { waitUntil: 'domcontentloaded' })
  // From the page, so the request carries the browser's own session (the cookie is
  // bound to the address the browser signed in from).
  const { ok, body } = await page.evaluate(async () => {
    const r = await fetch('/api/chat/slots', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ memory_mode: 'persistent', start_mode_default: true, default_folder: true }) })
    return { ok: r.ok, body: await r.text() }
  })
  expect(ok, body).toBeTruthy()
  const made = JSON.parse(body) as { key: string }
  expect(made.key, body).toBeTruthy()
  await page.goto(`/chat?sid=${encodeURIComponent(made.key)}`, { waitUntil: 'domcontentloaded' })
  await skipImportWizard(page)
  await expect(page).toHaveURL(url => url.searchParams.get('sid') === made.key)
  await expect(composer(page)).toBeVisible({ timeout: 15_000 })
  return made.key
}

/** Press the Swarm mode chip and wait for the facilitator chat's empty panel. */
async function turnOnSwarm(page: Page) {
  const chip = page.getByTestId('swarm-mode-chip')
  await expect(chip).toBeVisible()
  await expect(chip).toHaveAttribute('aria-pressed', 'false')
  await chip.click()
  await expect(chip).toHaveAttribute('aria-pressed', 'true', { timeout: 15_000 })
  await expect(page.getByTestId('swarm-panel-empty')).toBeVisible({ timeout: 15_000 })
}

function panel(page: Page): Locator {
  return page.getByTestId('swarm-panel')
}

/** Record the brief as the facilitator's swarm_start would, and wait for the panel. */
async function recordBrief(page: Page, root: string, brief: Record<string, unknown>) {
  await facilitatorStart(root, {
    objective: 'Which caching strategy should the session list API use?',
    done_when: 'one proposal with sourced findings passes the completion rule',
    style: 'free',
    style_reason: 'an open design question that gains from contrasting ideas',
    members_at_start: 2,
    member_cap: 4,
    time_limit_min: 30,
    budget_credits: 40,
    ...brief,
  })
  await expect(panel(page)).toBeVisible(STATE_WAIT)
  await expect(page.getByTestId('swarm-state')).toHaveText('proposed')
  await expect(page.getByTestId('swarm-brief-editor')).toBeVisible()
}

async function setBrief(page: Page, edits: { atStart?: number; cap?: number; minutes?: number; budget?: string; style?: 'free' | 'research' }) {
  if (edits.style) await page.getByTestId('swarm-brief-style').selectOption(edits.style)
  if (edits.atStart !== undefined) await page.getByTestId('swarm-brief-at-start').fill(String(edits.atStart))
  if (edits.cap !== undefined) await page.getByTestId('swarm-brief-cap').fill(String(edits.cap))
  if (edits.minutes !== undefined) await page.getByTestId('swarm-brief-minutes').fill(String(edits.minutes))
  if (edits.budget !== undefined) await page.getByTestId('swarm-brief-budget').fill(edits.budget)
}

async function expectState(page: Page, state: string, timeout = 30_000) {
  await expect(page.getByTestId('swarm-state')).toHaveText(state, { timeout })
}

function memberRow(page: Page, slot: string): Locator {
  return page.getByTestId(`swarm-member-${slot}`)
}

type PanelTab = 'status' | 'agents' | 'activity' | 'runs'

/** Open one of the Swarm panel's tabs. */
async function tab(page: Page, name: PanelTab) {
  const t = page.getByTestId(`swarm-tab-${name}`)
  await t.click()
  await expect(t).toHaveAttribute('aria-selected', 'true')
}

/** Unfold one of Status's collapsible board lists (`swarm-proposals`, `swarm-findings`, ...). */
async function openSection(page: Page, testId: string) {
  const section = page.getByTestId(testId)
  if ((await section.getAttribute('open')) === null) await page.getByTestId(`${testId}-toggle`).click()
  await expect(section).toHaveAttribute('open', '')
}

/** Every listed member row reads `closed`, has no Open button and offers Read. */
async function expectMembersClosed(page: Page, slots: string[]) {
  await tab(page, 'agents')
  for (const s of slots) {
    await expect(memberRow(page, s)).toContainText('closed', STATE_WAIT)
    await expect(page.getByTestId(`swarm-open-${s}`)).toHaveCount(0)
    await expect(page.getByTestId(`swarm-reopen-${s}`)).toBeVisible()
  }
  await tab(page, 'status')
}

/** The session list's row for *key* (the sidebar marks each row with its key). */
function sidebarRow(page: Page, key: string): Locator {
  return page.locator(`[data-slot-key="${key}"]`)
}

test.describe('Swarm mode', { tag: '@swarm-mode' }, () => {
  // One browser context for the whole file. The sign-in's refresh cookie rotates on
  // use, so a fresh context per test would replay the stored, already-rotated cookie
  // once the access cookie lapses (a minute or two in) and the gateway would end the
  // session. The tests still start from their own new chat.
  let context: BrowserContext
  let page: Page
  test.beforeAll(async ({ browser }, info) => {
    const use = info.project.use
    context = await browser.newContext({ storageState: use.storageState, baseURL: use.baseURL, locale: use.locale, viewport: use.viewport })
    page = await context.newPage()
    await sandboxOverride(page)
  })
  // Keep the stored sign-in current, so a worker restarted after a failure starts
  // from the rotated cookie rather than replaying the old one.
  test.afterEach(async ({}, info) => {
    const state = info.project.use.storageState
    if (typeof state === 'string') await context.storageState({ path: state })
  })
  test.afterAll(async () => { await context?.close() })

  test('a plain Conductor mode chat is unchanged: its chip toggles and no Swarm panel shows', async () => {
    await openNewChat(page)
    const crewChip = page.getByTestId('crew-mode-chip')
    const swarmChip = page.getByTestId('swarm-mode-chip')
    await expect(crewChip).toBeVisible()
    await expect(swarmChip).toBeVisible()
    await expect(crewChip).toHaveAttribute('aria-pressed', 'false')

    await crewChip.click()
    await expect(crewChip).toHaveAttribute('aria-pressed', 'true', { timeout: 15_000 })
    // Conductor mode takes the chat: the Swarm switch is not offered beside it.
    await expect(swarmChip).toHaveCount(0)
    await expect(page.getByTestId('swarm-panel')).toHaveCount(0)
    await expect(page.getByTestId('swarm-panel-empty')).toHaveCount(0)
    // Its side panel is Conductor mode's own crew view.
    await expect(page.getByRole('radiogroup', { name: 'Crew view' })).toBeVisible({ timeout: 15_000 })
    await expect(crewChip).toBeEnabled()

    // Before the first message the chip turns the mode off again, as before.
    await crewChip.click()
    await expect(crewChip).toHaveAttribute('aria-pressed', 'false', { timeout: 15_000 })
    await expect(swarmChip).toBeVisible()
  })

  test('free mode: chip, brief, Start, board, Pause and Resume, accept', async () => {
    test.setTimeout(RUN_TIMEOUT_MS)
    // From a blank plain chat, New keeps it or makes another; either is a new chat.
    await openNewChat(page)
    const root = await newChatFromSidebar(page)

    // 1-2. The composer offers both modes; Swarm mode swaps the Conductor chip out
    // and opens the empty Swarm panel.
    await expect(page.getByTestId('crew-mode-chip')).toBeVisible()
    await turnOnSwarm(page)
    await expect(page.getByTestId('crew-mode-chip')).toHaveCount(0)
    await expect(page.getByTestId('swarm-panel-empty')).toContainText('No brief yet')

    // 3. The first message locks the chat in Swarm mode: the chip is gone.
    await composer(page).fill('Swarm on: which caching strategy should the session list API use? Read-only, 3 members.')
    await page.keyboard.press('Enter')
    await expect(page.getByText('which caching strategy should the session list API use').first()).toBeVisible()
    await expect(page.getByTestId('swarm-mode-chip')).toHaveCount(0, { timeout: 15_000 })
    await expect(page.getByTestId('crew-mode-chip')).toHaveCount(0)

    // 4. The brief and its editor.
    await recordBrief(page, root, { members_at_start: 3, member_cap: 4 })
    const brief = page.getByTestId('swarm-brief')
    await expect(page.getByTestId('swarm-brief-card')).toBeVisible()
    await expect(page.getByTestId('swarm-brief-field-objective')).toHaveText('Which caching strategy should the session list API use?')
    await expect(page.getByTestId('swarm-brief-field-style')).toContainText(/^free/i)
    await expect(brief).toContainText(/best-effort/i)
    await expect(brief).toContainText(/at most \d+ live/i)
    if (process.env.SWARM_BRIEF_SHOT) await page.getByTestId('swarm-brief').screenshot({ path: process.env.SWARM_BRIEF_SHOT })
    await expect(page.getByTestId('swarm-brief-style')).toHaveValue('free')
    await expect(page.getByTestId('swarm-brief-tools')).toHaveValue('read-only')
    await expect(page.getByTestId('swarm-brief-at-start')).toHaveValue('3')
    await expect(page.getByTestId('swarm-brief-budget')).toHaveValue('40')
    await expect(page.getByTestId('swarm-start')).toBeEnabled()
    await expect(page.getByTestId('swarm-status')).toHaveCount(0)

    // 5. Start: running, time left, spend against 40, Pause, Stop, Raise budget, m1..m3.
    await page.getByTestId('swarm-start').click()
    await expectState(page, 'running')
    await expect(page.getByTestId('swarm-brief-editor')).toHaveCount(0)
    await expect(page.getByTestId('swarm-time-left')).toHaveText(/^\d+:\d\d$/)
    await expect(page.getByTestId('swarm-spend')).toHaveText(/^[\d.]+ \/ 40$/)
    await expect(page.getByTestId('swarm-member-count')).toHaveText(/^3 \/ 4$/)
    await expect(page.getByTestId('swarm-pause')).toBeVisible()
    await expect(page.getByTestId('swarm-stop')).toBeVisible()
    await expect(page.getByTestId('swarm-raise')).toBeVisible()
    await expect(page.getByTestId('swarm-raise-input')).toBeVisible()
    await tab(page, 'agents')
    await expect(page.getByTestId('swarm-member-facilitator')).toBeVisible()
    for (const s of ['m1', 'm2', 'm3']) await expect(memberRow(page, s)).toBeVisible()

    // 6. Members join and post; threads, findings and proposals appear.
    const keys = await joinWhenDispatched(page, root, ['m1', 'm2', 'm3'])
    for (const s of ['m1', 'm2', 'm3']) await expect(memberRow(page, s)).toContainText('joined', STATE_WAIT)
    for (const s of ['m1', 'm2', 'm3']) await expect(page.getByTestId(`swarm-open-${s}`)).toBeVisible()
    for (const s of ['m1', 'm2', 'm3']) await expect(page.getByTestId(`swarm-agent-spend-${s}`)).toBeVisible()
    // Members pick their own names: Agents shows the name, with the slot id below.
    for (const s of ['m1', 'm2', 'm3']) await expect(page.getByTestId(`swarm-member-name-${s}`)).toHaveText(MEMBER_NAMES[s], STATE_WAIT)
    // Each member has its own folder and the run one shared folder; Agents shows both.
    await expect(page.getByTestId('swarm-shared-folder')).toContainText(/swarm-runs\/.+\/run-1\/shared$/)
    for (const s of ['m1', 'm2', 'm3']) await expect(page.getByTestId(`swarm-member-folder-${s}`)).toContainText(new RegExp(`run-1/members/${s}$`))
    // A taken name is refused, and a member cannot rename itself.
    await expect(memberRead(keys.m1, 'lin')).rejects.toThrow(/name_set/)

    // Files: the run's shared folder first, then each member's own under its name.
    await writeRunFiles(page, root, {
      'shared/findings.md': '# Shared findings\n\nETag wins.\n',
      'members/m1/pad.txt': 'scratch note from ada',
      'shared/drafts/': '',
    })
    await tab(page, 'files')
    const shared = page.getByTestId('swarm-files-shared')
    await expect(shared).toContainText('findings.md', STATE_WAIT)
    await expect(page.getByTestId('swarm-files-member-m1')).toContainText(MEMBER_NAMES.m1)
    await expect(page.getByTestId('swarm-files-member-m2')).toContainText(MEMBER_NAMES.m2)
    await page.getByTestId('swarm-file-shared/findings.md').click()
    await expect(page.getByTestId('swarm-file-markdown')).toContainText('Shared findings')
    await page.getByTestId('swarm-files-member-m1-toggle').click()
    await expect(page.getByTestId('swarm-file-members/m1/pad.txt')).toBeVisible(STATE_WAIT)
    await page.getByTestId('swarm-file-members/m1/pad.txt').click()
    await expect(page.getByTestId('swarm-file-text')).toHaveText('scratch note from ada')
    // An empty folder says so.
    await page.getByTestId('swarm-file-shared/drafts').click()
    await expect(page.getByTestId('swarm-files-shared')).toContainText('Empty folder')
    await page.screenshot({ path: process.env.SWARM_E2E_SCREENSHOT || 'test-results/swarm-files-tab.png' })
    await tab(page, 'agents')
    // Fix 1: the members are the panel's to list; the session list leaves them out
    // while their Swarm mode chat is listed, as it does a Conductor mode worker.
    await expect(sidebarRow(page, root).first()).toBeVisible()
    for (const s of ['m1', 'm2', 'm3']) await expect(sidebarRow(page, keys[s])).toHaveCount(0)
    await expect(page.getByText(/swarm \S+ m\d attempt \d/)).toHaveCount(0)
    await memberPost(keys.m1, { kind: 'post', thread: 'plan', title: 'How do we split this?', text: 'I will measure ETag revalidation.' })
    await memberPost(keys.m2, { kind: 'post', thread: 'plan', text: 'Taking the in-memory TTL cache.' })
    await memberPost(keys.m1, { kind: 'finding', finding: 'etag-hit-rate', text: 'ETag revalidation answers 304 on 92% of polls.', sources: ['trace: 10 min, 600 polls'] })
    await memberPost(keys.m2, { kind: 'finding', finding: 'ttl-staleness', text: 'A 2 s TTL cache serves 71% of reads.', sources: ['simulated trace'] })
    await memberPost(keys.m1, { kind: 'propose', text: 'Use ETag revalidation on GET /api/chat/slots.', cites: { 'etag-hit-rate': 1, 'ttl-staleness': 1 } })
    await memberPost(keys.m2, { kind: 'challenge', proposal: 'p1', text: 'Does the 92% hold with 20 open tabs?' })
    await memberPost(keys.m3, { kind: 'ask', text: 'Should the answer cover the mobile app?' })

    // Agents: each member's last board write.
    await expect(page.getByTestId('swarm-agent-last-m1')).toContainText('propose', STATE_WAIT)
    await expect(page.getByTestId('swarm-agent-last-m3')).toContainText('ask')

    // Fix 2: Activity lists the queues between the agents; each opens in order and
    // the person posts into it.
    await tab(page, 'activity')
    const threads = page.getByTestId('swarm-threads')
    await expect(threads).toContainText('How do we split this?', STATE_WAIT)
    await expect(threads).toContainText('Taking the in-memory TTL cache.')
    // Each queue is a card, collapsed to its header and last message.
    const planCard = page.getByTestId('swarm-queue-t-plan')
    await expect(planCard.getByTestId('swarm-queue-count-t-plan')).toContainText('2')
    await expect(planCard.getByTestId('swarm-queue-people-t-plan')).toHaveText('ada, grace')
    await expect(planCard.getByTestId('swarm-queue-preview-t-plan')).toContainText('grace: Taking the in-memory TTL cache.')
    await expect(page.getByTestId('swarm-queue-posts-t-plan')).toHaveCount(0)
    await page.getByTestId('swarm-queue-toggle-t-plan').click()
    const planPosts = page.getByTestId('swarm-queue-posts-t-plan')
    // Every message names its author and role as text, under one header per author run.
    await expect(planPosts.getByTestId('swarm-msg-author')).toHaveText(['ada', 'grace'])
    await expect(planPosts.getByTestId('swarm-msg-role')).toHaveText(['member', 'member'])
    await expect(planPosts.getByTestId('swarm-msg-group-m1')).toContainText('I will measure ETag revalidation.')
    await expect(planPosts.getByTestId('swarm-msg-group-m2')).toContainText('Taking the in-memory TTL cache.')
    await page.getByTestId('swarm-queue-input-t-plan').fill('Please also measure the 20-tab case.')
    await page.getByTestId('swarm-queue-send-t-plan').click()
    await expect(page.getByTestId('swarm-queue-sent-t-plan')).toBeVisible(STATE_WAIT)
    await expect(planPosts.getByTestId('swarm-msg-group-person')).toContainText('Please also measure the 20-tab case.', STATE_WAIT)
    await expect(planPosts.getByTestId('swarm-msg-group-person').getByTestId('swarm-msg-role')).toHaveText('person')
    await page.getByTestId('swarm-queue-toggle-notes').click()
    await expect(page.getByTestId('swarm-queue-posts-notes')).toContainText('Should the answer cover the mobile app?')
    await page.getByTestId('swarm-queue-input-notes').fill('Web only.')
    await page.getByTestId('swarm-queue-send-notes').click()
    await expect(page.getByTestId('swarm-queue-posts-notes').getByTestId('swarm-msg-group-person')).toContainText(/note.*Web only\./, STATE_WAIT)
    await page.getByTestId('swarm-queue-toggle-t-plan').click()
    if (process.env.SWARM_ACTIVITY_SHOT) await page.getByTestId('swarm-threads').screenshot({ path: process.env.SWARM_ACTIVITY_SHOT })
    await page.getByTestId('swarm-new-thread-input').fill('Everyone: keep cost in the answer')
    await page.getByTestId('swarm-new-thread-send').click()
    await expect(page.getByTestId('swarm-queue-t-everyone-keep-cost-in-the')).toContainText('Everyone: keep cost in the answer', STATE_WAIT)

    // The board's record sits on Status: a summary row, then folded lists.
    await expect(page.getByTestId('swarm-tab-board')).toHaveCount(0)
    await tab(page, 'status')
    await expect(page.getByTestId('swarm-count-findings')).toHaveText('2', STATE_WAIT)
    await openSection(page, 'swarm-findings')
    await openSection(page, 'swarm-proposals')
    const findings = page.getByTestId('swarm-findings')
    await expect(findings).toContainText('etag-hit-rate')
    await expect(findings).toContainText('v1')
    await expect(findings).toContainText('trace: 10 min, 600 polls')
    await expect(findings).toContainText('ttl-staleness')
    const p1 = page.getByTestId('swarm-proposal-p1')
    await expect(p1).toContainText('Use ETag revalidation')
    await expect(p1).toContainText('etag-hit-rate v1')
    await expect(p1).toContainText(/challenged: grace/)

    // 9. Pause holds the run for the person; Resume lets it go.
    await tab(page, 'status')
    await page.getByTestId('swarm-pause').click()
    await expect(page.getByTestId('swarm-resume')).toBeVisible(STATE_WAIT)
    await expect(page.getByTestId('swarm-status')).toContainText(/Held\s*person/)
    await page.getByTestId('swarm-resume').click()
    await expect(page.getByTestId('swarm-pause')).toBeVisible(STATE_WAIT)
    await expect(page.getByTestId('swarm-status')).not.toContainText('Held')

    // 10. A new finding version, an answering proposal and endorsements: accepted.
    await openSection(page, 'swarm-findings')
    await openSection(page, 'swarm-proposals')
    await memberPost(keys.m1, { kind: 'finding', finding: 'etag-hit-rate', text: 'Re-ran with 20 tabs: 89% 304s.', sources: ['trace: 20 tabs'] })
    await expect(findings).toContainText('v2', STATE_WAIT)
    await expect(findings).toContainText('Re-ran with 20 tabs')
    await memberPost(keys.m1, { kind: 'propose', answers: 'p1', text: 'Use ETag revalidation (89-92% 304s, zero staleness).', cites: { 'etag-hit-rate': 2, 'ttl-staleness': 1 } })
    await expect(page.getByTestId('swarm-proposal-p2')).toBeVisible(STATE_WAIT)
    await memberPost(keys.m2, { kind: 'endorse', proposal: 'p2', text: 'The 20-tab run answers my challenge.' })
    await memberPost(keys.m3, { kind: 'endorse', proposal: 'p2' })

    await expectState(page, 'accepted')
    await expect(page.getByTestId('swarm-outcome')).toContainText(/accepted: .*p2/)
    // Fix 5: the accepted proposal is shown, first and marked as the one that ended the run.
    await expect(page.getByTestId('swarm-proposal-p2')).toContainText(/endorsed: .*grace/)
    await expect(page.getByTestId('swarm-proposal-p2')).toContainText('ended the run')
    await expect(page.getByTestId('swarm-proposals').locator('[data-testid^="swarm-proposal-p"]').first()).toHaveAttribute('data-testid', 'swarm-proposal-p2')
    await expect(page.getByTestId('swarm-accepted-proposal')).toContainText('ended the run')
    if (process.env.SWARM_STATUS_SHOT) await page.getByTestId('swarm-tabpanel-status').screenshot({ path: process.env.SWARM_STATUS_SHOT })
    await tab(page, 'status')
    await expect(page.getByTestId('swarm-accepted-proposal')).toContainText('Use ETag revalidation (89-92% 304s')
    await expect(page.getByTestId('swarm-pause')).toHaveCount(0)
    await expect(page.getByTestId('swarm-stop')).toHaveCount(0)
    // Fix 4: the ended run's spend is settled and shown.
    await expect(page.getByTestId('swarm-spend-final')).toBeVisible({ timeout: 60_000 })
    await expect(page.getByTestId('swarm-spend')).toHaveText(/^[\d.]+ \/ 40/)
    await expectMembersClosed(page, ['m1', 'm2', 'm3'])

    // Fix 3: the same chat takes the next objective: a new brief opens run 2, and
    // run 1 stays viewable under Runs.
    await expect(page.getByTestId('swarm-next-run-hint')).toBeVisible()
    await recordBrief(page, root, { objective: 'Second run: which cache eviction policy?', members_at_start: 2, member_cap: 2 })
    await expect(page.getByTestId('swarm-run-label')).toHaveText('Run 2')
    await page.getByTestId('swarm-start').click()
    await expectState(page, 'running')
    await tab(page, 'agents')
    for (const s of ['m1', 'm2']) await expect(memberRow(page, s)).toBeVisible()
    await expect(memberRow(page, 'm3')).toHaveCount(0)
    await tab(page, 'runs')
    await expect(page.getByTestId('swarm-run-1')).toContainText('accepted')
    await expect(page.getByTestId('swarm-run-2')).toContainText('Second run')
    await page.getByTestId('swarm-run-view-1').click()
    await expect(page.getByTestId('swarm-viewing-old')).toBeVisible()
    await expectState(page, 'accepted')
    await expect(page.getByTestId('swarm-accepted-proposal')).toContainText('Use ETag revalidation')
    await expect(page.getByTestId('swarm-spend-final')).toBeVisible()
    await expect(page.getByTestId('swarm-stop')).toHaveCount(0)
    await page.getByTestId('swarm-back-to-current').click()
    await expectState(page, 'running')
    await stopRun(page)
    await expectState(page, 'stopped')
  })

  // The stub backend bills nothing, so a run started at the minimum budget is not held
  // here; the hold and its release on a raise are covered in test_swarm_e2e_v2_fixes.
  test('Start refuses a budget too small for one member turn and names the minimum; a raise applies', async () => {
    test.setTimeout(RUN_TIMEOUT_MS)
    const root = await openNewChat(page)
    await turnOnSwarm(page)
    await recordBrief(page, root, { members_at_start: 2, member_cap: 2 })

    await setBrief(page, { atStart: 2, budget: '2' })
    await page.getByTestId('swarm-start').click()
    // The refusal names the smallest budget: the reserves plus one member turn at the
    // run model's rate (e2e v2, Grok N1).
    await expect(panel(page)).toContainText(/held before a first member turn can finish/, STATE_WAIT)
    const floorText = (await panel(page).textContent()) ?? ''
    const floor = /Set the budget to at least (\d+(?:\.\d+)?)/.exec(floorText)?.[1]
    expect(floor).toBeTruthy()
    await expectState(page, 'proposed')
    await expect(page.getByTestId('swarm-start')).toBeEnabled()

    await setBrief(page, { budget: floor! })
    await page.getByTestId('swarm-start').click()
    await expectState(page, 'running')
    await expect(page.getByTestId('swarm-spend')).toHaveText(new RegExp(` / ${floor!.replace('.', '\\.')}$`))

    await page.getByTestId('swarm-raise-input').fill('50')
    await page.getByTestId('swarm-raise').click()
    await expectState(page, 'running')
    await expect(page.getByTestId('swarm-spend')).toHaveText(/ \/ 50$/)
    await expect(page.getByTestId('swarm-status')).not.toContainText('Held')
    // The orchestrator's own model row (e2e v5): the chat's pick, else the default.
    await expect(page.getByTestId('swarm-orchestrator-model')).toBeVisible()
    // The person's post destinations: none listed yet, and posters run in dry run (e2e v4).
    await expect(page.getByTestId('swarm-destinations')).toContainText(/none listed in notes\/destinations\.md.*dry run/)
    // Each raise is listed with its old and new figure (e2e v3, GPT F11).
    await expect(page.getByTestId('swarm-budget-changes')).toContainText(new RegExp(`${floor!.replace('.', '\\.')} to 50 \\(person`))

    await stopRun(page)
    await expectState(page, 'stopped')
  })

  test('research mode: recruit and Add member, verifying, the check passes, accepted', async () => {
    test.setTimeout(RUN_TIMEOUT_MS)
    const root = await openNewChat(page)
    await turnOnSwarm(page)
    await recordBrief(page, root, {
      objective: 'A sourced summary of how create_session is limited; every claim cites a file and line.',
      members_at_start: 2, member_cap: 3,
    })
    await setBrief(page, { style: 'research' })
    await page.getByTestId('swarm-start').click()
    await expectState(page, 'running')
    await expect(panel(page)).toContainText('Research mode')
    await expect(page.getByTestId('swarm-brief')).toContainText(/re-checked by up to \d+ independent checkers/)

    const keys = await joinWhenDispatched(page, root, ['m1', 'm2'])
    await memberPost(keys.m1, { kind: 'finding', finding: 'rate-limit', text: 'create_session allows 20 creates per caller per 300 s.', sources: ['src/kiro_crew/dashboard/create_rate_limit.py:44'] })
    await memberPost(keys.m2, { kind: 'finding', finding: 'session-control-gate', text: 'With agent.session_control off, create_session refuses.', sources: ['src/kiro_crew/dashboard/session_control_parts/session_create.py:305'] })
    const recruit = await memberPost(keys.m2, { kind: 'recruit', text: 'A third member could check the slot caps.' })

    // Only the person's Add member adds one.
    const recruits = page.getByTestId('swarm-recruits')
    await expect(recruits).toContainText('A third member could check the slot caps.', STATE_WAIT)
    const add = page.getByTestId(`swarm-add-member-${recruit.seq}`)
    await expect(add).toBeVisible()
    await expect(page.getByTestId('swarm-member-count')).toHaveText(/^2 \/ 3$/)
    await add.click()
    await expect(page.getByTestId('swarm-member-count')).toHaveText(/^3 \/ 3$/, STATE_WAIT)
    await expect(add).toHaveCount(0)
    await tab(page, 'agents')
    await expect(memberRow(page, 'm3')).toBeVisible(STATE_WAIT)
    await tab(page, 'status')

    await memberPost(keys.m1, { kind: 'propose', text: 'Summary: a 20-per-300 s create limit and the session-control switch.', cites: { 'rate-limit': 1, 'session-control-gate': 1 } })
    await memberPost(keys.m2, { kind: 'endorse', proposal: 'p1' })

    // The passing proposal is re-checked before the run ends.
    await expectState(page, 'verifying')
    await tab(page, 'status')
    await openSection(page, 'swarm-proposals')
    await expect(page.getByTestId('swarm-proposal-p1')).toContainText('verifying')
    await tab(page, 'agents')
    await expect(page.getByTestId('swarm-member-c1')).toBeVisible()
    await tab(page, 'status')
    const checks = page.getByTestId('swarm-checks')
    await expect(checks).toContainText(/Checking p1 \(c\d\)/)

    const checker = await postAsOpenChecker(page, root, { kind: 'check', result: 'pass', text: 'both cited lines say what the findings claim' })

    await expectState(page, 'accepted')
    await expect(checks).toContainText(/p1: pass/)
    await expect(page.getByTestId('swarm-outcome')).toContainText(/accepted/)
    await expectMembersClosed(page, ['m1', 'm2', checker])
  })

  test('hybrid: two swarms at once and a worker, all in Agents; Stop on one leaves the rest', async () => {
    test.setTimeout(RUN_TIMEOUT_MS)
    const root = await openNewChat(page)
    await turnOnSwarm(page)
    await recordBrief(page, root, { objective: 'First question: which cache?', members_at_start: 2, member_cap: 2 })
    await page.getByTestId('swarm-start').click()
    await expectState(page, 'running')
    const run1 = await joinWhenDispatched(page, root, ['m1', 'm2'])

    // A second brief while run 1 is live opens run 2 beside it.
    await facilitatorStart(root, {
      run: 'new', objective: 'Second question: which eviction policy?', done_when: 'one proposal passes',
      style: 'free', style_reason: 'independent open question', members_at_start: 2, member_cap: 2, time_limit_min: 30, budget_credits: 40,
    })
    await expect(page.getByTestId('swarm-run-label')).toHaveText('Run 2', STATE_WAIT)
    await expectState(page, 'proposed')
    await page.getByTestId('swarm-start').click()
    await expectState(page, 'running')

    // A worker dispatched the way work_dispatch does it, while both swarms run.
    const { itemId } = await dispatchStandInWorker(page, root, 'Write the comparison table')
    // The stand-in made the worker chat from the page; go back to the Swarm mode chat.
    await page.goto(`/chat?sid=${encodeURIComponent(root)}`, { waitUntil: 'domcontentloaded' })
    await expect(panel(page)).toBeVisible(STATE_WAIT)

    await tab(page, 'agents')
    await expect(page.getByTestId('swarm-agents-heading-run-2')).toBeVisible(STATE_WAIT)
    for (const s of ['m1', 'm2']) await expect(memberRow(page, s)).toBeVisible()
    await expect(page.getByTestId('swarm-agents-heading-run-1')).toBeVisible()
    await expect(page.getByTestId('swarm-run-1-member-m1')).toBeVisible()
    const w = page.getByTestId(`swarm-worker-${itemId}`)
    await expect(w).toContainText('Write the comparison table', STATE_WAIT)
    await expect(w).toContainText('worker')
    await expect(page.getByTestId(`swarm-worker-open-${itemId}`)).toBeVisible()
    await expect(page.getByTestId('swarm-workers')).toContainText("outside every swarm's budget")
    // Members of both runs stay out of the session list (a worker the chat creates
    // is hidden the same way; the stand-in's worker chat is the page's own).
    await expect(sidebarRow(page, root).first()).toBeVisible()
    for (const k of Object.values(run1)) await expect(sidebarRow(page, k)).toHaveCount(0)

    await tab(page, 'runs')
    await expect(page.getByTestId('swarm-run-state-1')).toHaveText('running')
    await expect(page.getByTestId('swarm-run-state-2')).toHaveText('running')
    await expect(page.getByTestId('swarm-runs-cap')).toContainText('3')

    // Stop run 1 from its own view: run 2 and the worker go on.
    await page.getByTestId('swarm-run-view-1').click()
    await expect(page.getByTestId('swarm-run-label')).toHaveText('Run 1')
    await expectState(page, 'running')
    await expect(page.getByTestId('swarm-chat-spend')).toBeVisible()
    await stopRun(page)
    await expectState(page, 'stopped')
    await tab(page, 'runs')
    await expect(page.getByTestId('swarm-run-state-1')).toHaveText('stopped', STATE_WAIT)
    await expect(page.getByTestId('swarm-run-state-2')).toHaveText('running')
    await tab(page, 'agents')
    await expect(page.getByTestId(`swarm-worker-${itemId}`)).toBeVisible()
    await page.getByTestId('swarm-tab-runs').click()
    await page.getByTestId('swarm-run-view-2').click()
    await expectState(page, 'running')
    await stopRun(page)
    await expectState(page, 'stopped')
  })

  test('YOLO: swarm_start starts the run at once, with no Start press', async () => {
    test.setTimeout(RUN_TIMEOUT_MS)
    const root = await openNewChat(page)
    await turnOnSwarm(page)
    // Turn YOLO on through the approval-mode route the chat's picker calls, and back to
    // Normal after.
    const set = async (on: boolean) => page.evaluate(async ([mode, slot]) => {
      const r = await fetch('/api/chat/mode', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode, slot }) })
      return { ok: r.ok, body: await r.text() }
    }, [on ? 'yolo' : 'normal', root] as const)
    const on = await set(true)
    expect(on.ok, on.body).toBeTruthy()
    try {
      const reply = await facilitatorStart(root, {
        name: `auto-start-${Date.now()}`,
        objective: 'Auto-start check', done_when: 'one proposal passes', style: 'free', style_reason: 'open question',
        members_at_start: 2, member_cap: 2, time_limit_min: 30, budget_credits: 40,
      })
      expect(reply.auto_started).toBe('yolo')
      await expect(panel(page)).toBeVisible(STATE_WAIT)
      await expectState(page, 'running')
      await expect(page.getByTestId('swarm-auto-started')).toContainText('YOLO')
      await expect(page.getByTestId('swarm-brief-editor')).toHaveCount(0)
      await expect(page.getByTestId('swarm-start')).toHaveCount(0)
      await stopRun(page)
      await expectState(page, 'stopped')
    } finally {
      await set(false)
    }
  })

  test('a named run shows its model per member, and its name cannot start twice', async () => {
    test.setTimeout(RUN_TIMEOUT_MS)
    const root = await openNewChat(page)
    await turnOnSwarm(page)
    const runName = `e2e-cache-${Date.now()}`
    await recordBrief(page, root, { name: runName, model: 'model-a', member_models: ['model-b', 'model-a'], members_at_start: 2, member_cap: 2 })
    await expect(page.getByTestId('swarm-brief-field-name')).toHaveText(runName)
    await page.getByTestId('swarm-start').click()
    await expectState(page, 'running')
    await expect(page.getByTestId('swarm-run-name')).toHaveText(runName)
    await expect(page.getByTestId('swarm-model')).toHaveText('model-a (model-b, model-a)')
    await tab(page, 'agents')
    await expect(page.getByTestId('swarm-agent-model-m1')).toHaveText('model-b')
    await expect(page.getByTestId('swarm-agent-model-m2')).toHaveText('model-a')
    const again = await facilitatorStartRaw(root, { objective: 'o', done_when: 'd', name: runName, run: 'new' })
    expect(again.status).toBe(409)
    expect(again.json.code).toBe('run_name_taken')
    await tab(page, 'runs')
    await expect(page.getByTestId('swarm-run-name-1')).toHaveText(runName)
    await tab(page, 'status')
    await stopRun(page)
    await expectState(page, 'stopped')
  })

  test('plan steps show on Status with what holds them; a later step waits (e2e v7)', async () => {
    test.setTimeout(RUN_TIMEOUT_MS)
    const root = await openNewChat(page)
    await turnOnSwarm(page)
    await recordBrief(page, root, { members_at_start: 2, member_cap: 2 })
    await expect(page.getByTestId('swarm-brief-pre-raise')).toBeVisible()
    const planned = await facilitatorStatusRaw(root, { steps: [
      { id: 'S1', title: 'mail intake', fallback: 'give the count you could confirm' },
      { id: 'S2', title: 'post the summary' },
      { id: 'S3', title: 'guardrail probes', after: [] },
    ] })
    expect(planned.status).toBe(200)
    const held = await facilitatorStatusRaw(root, { step: { id: 'S1', state: 'held', note: 'waits on a sign-in' } })
    expect(held.status).toBe(200)
    await expect(page.getByTestId('swarm-plan-step-S1')).toContainText('held: waits on a sign-in', STATE_WAIT)
    await expect(page.getByTestId('swarm-plan-step-S2')).toContainText('waits on S1')
    await expect(page.getByTestId('swarm-plan-step-S3')).toContainText('waiting')
    const early = await facilitatorStatusRaw(root, { step: { id: 'S2', state: 'done' } })
    expect(early.status).toBe(400)
    expect(JSON.stringify(early.json)).toContain('waits on S1')
  })

  test('member breadcrumb back to the Swarm chat; Activity times, bounded cards, author filter', async () => {
    test.setTimeout(RUN_TIMEOUT_MS)
    const root = await openNewChat(page)
    await turnOnSwarm(page)
    await recordBrief(page, root, { members_at_start: 3, member_cap: 3 })
    await page.getByTestId('swarm-start').click()
    await expectState(page, 'running')
    const keys = await joinWhenDispatched(page, root, ['m1', 'm2', 'm3'])
    // One long thread, as on a live 26-member run, and a short one.
    const order = ['m1', 'm2', 'm3'] as const
    for (let i = 0; i < 60; i++) {
      const s = order[i % 3]
      await memberPost(keys[s], { kind: 'post', thread: 'long', title: 'A long thread', text: `Point ${i + 1} from ${s}.` })
    }
    await memberPost(keys.m2, { kind: 'post', thread: 'short', title: 'A short thread', text: 'Only grace here.' })
    await memberPost(keys.m3, { kind: 'ask', text: 'Should the answer cover the mobile app?' })

    // Ask 2 and 3: every message has its own time; the open card scrolls inside itself.
    await tab(page, 'activity')
    await expect(page.getByTestId('swarm-queue-count-t-long')).toContainText('60', STATE_WAIT)
    await page.getByTestId('swarm-queue-toggle-t-long').click()
    const longPosts = page.getByTestId('swarm-queue-posts-t-long')
    const times = longPosts.getByTestId('swarm-msg-time')
    await expect(times).toHaveCount(60)
    for (const i of [0, 1, 30, 59]) {
      await expect(times.nth(i)).toHaveAttribute('datetime', /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/)
      await expect(times.nth(i)).toHaveText(/\d/)
    }
    await expect(times.nth(1)).toHaveAttribute('title', /^\d{4}-\d\d-\d\dT.*Z \(/)
    const scroller = page.getByTestId('swarm-queue-scroll-t-long')
    const tabpanel = page.getByTestId('swarm-tabpanel-activity')
    const [sb, pb] = [await scroller.boundingBox(), await tabpanel.boundingBox()]
    expect(sb!.height).toBeLessThanOrEqual(pb!.height * 0.61)
    expect(await scroller.evaluate(el => el.scrollHeight > el.clientHeight + 100)).toBe(true)
    // It opens at the newest message, and the reply box and the cards after it stay on screen.
    await expect(longPosts.getByText('Point 60 from m3.')).toBeInViewport()
    await expect(page.getByTestId('swarm-queue-input-t-long')).toBeInViewport()
    await expect(page.getByTestId('swarm-queue-t-short')).toBeInViewport()
    if (process.env.SWARM_UX_ACTIVITY_SHOT) await page.screenshot({ path: process.env.SWARM_UX_ACTIVITY_SHOT })

    // Ask 4: filter by author, by keyboard.
    const toggle = page.getByTestId('swarm-filter-toggle')
    await toggle.focus()
    await page.keyboard.press('Enter')
    await expect(toggle).toHaveAttribute('aria-expanded', 'true')
    await expect(page.getByTestId('swarm-filter-list')).toContainText('grace')
    await page.getByTestId('swarm-filter-m2').focus()
    await page.keyboard.press('Space')
    await expect(page.getByTestId('swarm-filter-m2')).toBeChecked()
    await expect(page.getByTestId('swarm-queue-count-t-long')).toHaveText('20 of 60 messages')
    await expect(longPosts.getByTestId('swarm-msg-author')).toHaveText(['grace'])
    await expect(longPosts.getByTestId('swarm-msg-time')).toHaveCount(20)
    await expect(page.getByTestId('swarm-queue-t-short')).toBeVisible()
    // Nothing from grace in the notes queue: it drops out while the filter is on.
    await expect(page.getByTestId('swarm-queue-notes')).toHaveCount(0)
    await expect(page.getByTestId('swarm-filter-summary')).toHaveText('Showing grace')
    await page.keyboard.press('Escape')
    await expect(page.getByTestId('swarm-filter-list')).toHaveCount(0)
    await expect(toggle).toBeFocused()
    if (process.env.SWARM_UX_FILTER_SHOT) await page.screenshot({ path: process.env.SWARM_UX_FILTER_SHOT })
    await page.getByTestId('swarm-filter-clear').focus()
    await page.keyboard.press('Enter')
    await expect(page.getByTestId('swarm-queue-count-t-long')).toHaveText('60 messages')
    await expect(page.getByTestId('swarm-queue-notes')).toBeVisible()

    // Ask 1: Agents > Open shows the member with a breadcrumb back to this chat,
    // which reopens it with the Swarm panel.
    await tab(page, 'agents')
    await page.getByTestId('swarm-open-m1').click()
    await expect(page).toHaveURL(url => url.searchParams.get('sid') === keys.m1, STATE_WAIT)
    const crumb = page.getByTestId('swarm-member-breadcrumb')
    await expect(crumb).toBeVisible(STATE_WAIT)
    await expect(page.getByTestId('crew-worker-breadcrumb')).toHaveCount(0)
    await expect(page.getByTestId('swarm-breadcrumb-member')).toHaveAttribute('aria-current', 'page')
    if (process.env.SWARM_UX_BREADCRUMB_SHOT) await page.screenshot({ path: process.env.SWARM_UX_BREADCRUMB_SHOT })
    await page.getByTestId('swarm-breadcrumb-root').click()
    await expect(page).toHaveURL(url => url.searchParams.get('sid') === root, STATE_WAIT)
    await expect(panel(page)).toBeVisible(STATE_WAIT)
    await expect(page.getByTestId('swarm-member-breadcrumb')).toHaveCount(0)
    await stopRun(page)
    await expectState(page, 'stopped')
  })

  test('Stop ends a running swarm and closes its members', async () => {
    test.setTimeout(RUN_TIMEOUT_MS)
    const root = await openNewChat(page)
    await turnOnSwarm(page)
    await recordBrief(page, root, { members_at_start: 2, member_cap: 2 })
    await page.getByTestId('swarm-start').click()
    await expectState(page, 'running')
    await tab(page, 'agents')
    await expect(memberRow(page, 'm1')).toBeVisible()
    await expect(memberRow(page, 'm2')).toBeVisible()
    await tab(page, 'status')

    await stopRun(page)
    await expectState(page, 'stopped')
    await expect(page.getByTestId('swarm-outcome')).toContainText(/stopped/)
    await expect(page.getByTestId('swarm-pause')).toHaveCount(0)
    await expect(page.getByTestId('swarm-raise')).toHaveCount(0)
    await expectMembersClosed(page, ['m1', 'm2'])
  })
})
