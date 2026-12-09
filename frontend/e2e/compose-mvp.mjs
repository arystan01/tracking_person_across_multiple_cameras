import { createHash } from 'node:crypto'
import { writeFile } from 'node:fs/promises'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright'

const url = 'https://localhost:8443'
const report = '../artifacts/compose-mvp/report.json'
const browser = await chromium.launch()
const context = await browser.newContext({ ignoreHTTPSErrors: true })
const page = await context.newPage()
page.setDefaultTimeout(45_000)
const cases = []
const digest = (data) => createHash('sha256').update(data).digest('hex')

async function get(path) {
  const result = await context.request.get(`${url}/dashboard-api/controls${path}`)
  if (!result.ok()) throw Error(`Controls GET ${result.status()}`)
  return result
}

async function waitForView(caseId, condition, phase, timeout = 90_000) {
  const deadline = Date.now() + timeout
  do {
    const view = await (await get(`/v1/cases/${caseId}/view`)).json()
    if (view.lifecycle === 'FAILED' || view.export?.status === 'FAILED') throw Error(`${phase} failed`)
    if (condition(view)) return view
    await delay(1000)
  } while (Date.now() < deadline)
  throw Error(`Timed out while ${phase}`)
}

try {
  await page.goto(url)
  await page.getByRole('textbox', { name: 'Username' }).fill('demo-admin')
  await page.getByLabel('Password', { exact: true }).fill(process.env.JAVES_BOOTSTRAP_PASSWORD)
  await page.getByRole('button', { name: /^Sign in$/i }).click()
  await page.getByRole('heading', { name: 'Search cases' }).waitFor()
  const catalog = await (await get('/v1/sites')).json()
  if (catalog.length !== 2) throw Error('Expected both site versions')
  const session = await context.request.get(`${url}/dashboard-api/session/me`)
  const { csrf_token: csrf } = await session.json()
  if (!csrf) throw Error('Missing authenticated CSRF token')

  async function mutate(caseId, endpoint, body) {
    for (let retry = 0; retry < 5; retry++) {
      const key = `${body.command_id ?? body.decision_id}-${retry}`
      const result = await context.request.post(`${url}/dashboard-api/controls/v1/cases/${caseId}${endpoint}`, {
        data: { ...body, occurred_at: new Date().toISOString() },
        headers: { 'X-JAVES-CSRF': csrf, 'Idempotency-Key': key },
      })
      if (result.ok()) return
      const code = (await result.json()).code
      if (result.status() !== 409 || code !== 'REVISION_CONFLICT') throw Error(`${endpoint} returned ${result.status()} ${code}`)
      await delay(1000)
    }
    throw Error(`${endpoint} did not settle after revision conflicts`)
  }

  for (const count of [4, 12]) {
    const siteId = `nvidia-mtmc-${count}cam`
    const site = catalog.find((entry) => entry.site_id === siteId)
    if (site?.cameras.length !== count) throw Error(`Invalid ${count}cam catalog`)
    console.log(`Starting real search for ${siteId}`)
    await page.getByRole('button', { name: 'New case' }).click()
    await page.getByLabel('Site and version').selectOption(`${siteId}@${site.site_version}`)
    await page.getByLabel('Last-known camera or zone').selectOption('Cam001')
    await page.getByLabel('Search end time').fill('09:00:04')
    await page.getByLabel('Reference photo').setInputFiles(`/tmp/javes-${count}cam-reference.jpg`)
    const creation = page.waitForResponse((res) => res.url().endsWith('/v1/cases') && res.request().method() === 'POST')
    await page.getByRole('button', { name: 'Create case', exact: true }).click()
    const created = await creation
    if (created.status() !== 201) throw Error(`Case creation returned ${created.status()}`)
    const { case_id: id } = await created.json()
    const details = await (await get(`/v1/cases/${id}`)).json()
    if (details.site_id !== siteId || details.site_version !== site.site_version) throw Error('Incorrect site pin')

    const found = (view) => view.candidates.find((candidate) => candidate.camera_id === 'Cam001' && candidate.clip_status === 'READY')
    let view = await waitForView(id, (value) => value.rendered_route_maps.length > 0 && found(value), 'waiting for a real Cam001 candidate and clip', 240_000)
    if (view.lifecycle === 'SEARCHING') {
      try {
        await mutate(id, '/commands/close', { command_id: `compose-close-${count}`, action: 'CLOSE' })
      } catch (error) {
        if ((await (await get(`/v1/cases/${id}/view`)).json()).lifecycle !== 'CLOSED') throw error
      }
    }
    view = await waitForView(id, (value) => value.lifecycle === 'CLOSED' && found(value), 'closing search')
    const candidate = found(view)
    const clip = view.clips.find(({ clip_id }) => clip_id === candidate.clip_id)
    if (!clip?.url) throw Error('Candidate is missing published clip URL')
    const mp4 = await (await get(clip.url)).body()
    if (!mp4.includes(Buffer.from('ftyp'))) throw Error('Invalid extracted MP4')
    await mutate(id, '/decisions', {
      decision_id: `compose-confirm-${count}`, candidate_id: candidate.candidate_id, tracklet_id: candidate.tracklet_id, decision: 'CONFIRM',
    })
    const confirmed = await waitForView(id, (value) => value.route_revision > view.route_revision && value.clips.some((entry) => entry.clip_id === candidate.clip_id && entry.state === 'CONFIRMED'), 'confirming candidate')
    const map = confirmed.rendered_route_maps[0]
    const svg = await (await get(map.url)).body()
    if (!svg.includes(Buffer.from('<svg')) || !confirmed.best_hypothesis.visits.some((visit) => visit.tracklet_ids.includes(candidate.tracklet_id))) throw Error('Invalid confirmed route')
    await page.getByRole('button', { name: 'Route map', exact: true }).click()
    const mapImage = page.getByLabel('Route map viewport').locator('img')
    await mapImage.waitFor()
    await mapImage.evaluate((image) => image.decode())

    await page.getByRole('button', { name: 'Merged video', exact: true }).click()
    const generate = page.locator('.merged-video-panel').getByRole('button', { name: 'Generate merged video' })
    await generate.waitFor()
    await generate.click()
    const dialog = page.getByRole('dialog')
    for (let attempt = 1; attempt <= 4; attempt++) {
      const submitted = page.waitForResponse((res) => res.url().endsWith('/commands/export') && res.request().method() === 'POST')
      await dialog.getByRole('button', { name: 'Confirm', exact: true }).click()
      const result = await submitted
      if (result.ok()) break
      const problem = await result.json()
      const canRetry = problem.code === 'REVISION_CONFLICT' || /route recalculation must complete/i.test(problem.detail ?? '')
      if (result.status() !== 409 || !canRetry || attempt === 4) {
        throw Error(`Export request returned ${result.status()} ${problem.code}: ${problem.detail ?? ''}`)
      }
      console.log(`Retrying export after a concurrent case update (${problem.code})`)
      await delay(1500)
    }
    const saved = await waitForView(id, (value) => value.lifecycle === 'SAVED' && value.export?.status === 'READY', 'generating merged video')
    const movie = page.getByLabel('Merged case video', { exact: true })
    await movie.waitFor()
    await page.waitForFunction(() => document.querySelector('video[aria-label="Merged case video"]')?.readyState >= 2)
    const merged = await (await get(saved.export.url)).body()
    if (!merged.includes(Buffer.from('ftyp'))) throw Error('Invalid merged MP4')
    cases.push({ site_id: siteId, case_id: id, route_sha256: digest(svg), clip_sha256: digest(mp4), merged_sha256: digest(merged), merged_bytes: merged.length })
    console.log(`${count}cam passed with a displayed route and playable merged video`)
    await page.getByRole('button', { name: 'All cases' }).click()
  }
  if (cases[0].route_sha256 === cases[1].route_sha256 || cases[0].clip_sha256 === cases[1].clip_sha256) throw Error('Archive site results collided')
  await writeFile(report, JSON.stringify({ status: 'PASS', cases }, null, 2))
} catch (error) {
  await writeFile(report, JSON.stringify({ status: 'FAIL', cases, error: String(error) }, null, 2))
  throw error
} finally {
  await browser.close()
}
