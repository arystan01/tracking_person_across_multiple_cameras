import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeAll, expect, it, vi } from 'vitest'
import { App } from '../App'
import { Controls, type CaseView } from '../controls'

// Operator features that must survive refactoring.
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

const demo = {
  username: 'operator', password: 'local-password', site_id: 'site', starts_at: '2026-01-01T01:00:00Z', ends_at: '2026-01-01T01:01:00Z',
  recordings: [{ camera_id: 'Cam001', video: '/dashboard-api/local-demo/Cam001.mp4', poster: '/dashboard-api/local-demo/Cam001.jpg' }],
}
const view: CaseView = {
  case_id: 'case-1', lifecycle: 'CLOSED', revision: 1, route_revision: 1, done: true, rendered_route_maps: [], search_progress: {}, watch: [],
  candidates: [{ candidate_id: 'a', tracklet_id: 't', camera_id: 'Cam001', decision_state: 'CONFIRMED' }, { candidate_id: 'b', tracklet_id: 'u', decision_state: 'UNREVIEWED' }],
  unobserved_windows: [{ camera_id: 'Cam003', reason: 'offline' }], errors: [],
  best_hypothesis: { visits: [{ t_in: '2026-01-01T01:00:20Z', camera_id: 'Cam001', tracklet_ids: ['t'] }] },
}
const summary = {
  case_id: 'case-1', target_id: 'Woman in red dress', site_id: 'site', site_version: 'v1', lifecycle: 'CLOSED',
  created_at: '2026-01-01T02:00:00Z', updated_at: '2026-01-01T02:00:00Z', revision: 1, route_revision: 1,
}
function setup(local: boolean, signedIn = true) {
  vi.stubGlobal('fetch', vi.fn(async () => local ? Response.json(demo) : new Response(null, { status: 404 })))
  const user = { user_id: 'u', username: 'operator', role: 'ADMIN' as const, permissions: ['*'], must_change_password: false }
  const session = vi.spyOn(Controls.prototype, 'session')
  if (signedIn) session.mockResolvedValue({ user, expires_at: '2026-01-01T08:00:00Z', csrf_token: 'x' })
  else session.mockRejectedValue(new Error('signed out'))
  vi.spyOn(Controls.prototype, 'cases').mockResolvedValue([summary])
  vi.spyOn(Controls.prototype, 'sites').mockResolvedValue([{ site_id: 'site', site_version: 'v1', display_name: 'Site', timezone: 'Asia/Seoul', cameras: [{ camera_id: 'Cam001', display_name: 'Cam001' }], zones: [] }])
  vi.spyOn(Controls.prototype, 'view').mockResolvedValue(view)
  vi.spyOn(Controls.prototype, 'detail').mockResolvedValue({
    ...summary, profile: 'ADULT', params_version: 'p', last_known: { camera_id: 'Cam001', time: '2026-01-01T01:00:00Z' },
    window: { start: demo.starts_at, end: demo.ends_at }, reference_preview_url: '/v1/cases/case-1/reference',
  })
  vi.spyOn(Controls.prototype, 'media').mockRejectedValue(new Error('Image unavailable'))
  vi.spyOn(Controls.prototype, 'events').mockResolvedValue([])
  vi.spyOn(Controls.prototype, 'decisions').mockResolvedValue([])
  vi.spyOn(Controls.prototype, 'legalHolds').mockResolvedValue([])
  render(<App/>)
}

it('shows the title, counts, details, report and camera wall for a case', async () => {
  setup(true)
  expect(await screen.findByRole('button', { name: 'Create demo case' })).toBeInTheDocument()
  fireEvent.click(await screen.findByRole('button', { name: /Woman in red dress/ }))
  expect(await screen.findByRole('heading', { level: 1, name: 'Woman in red dress' })).toBeInTheDocument()
  const strip = document.querySelector<HTMLElement>('.case-strip')!
  expect([...strip.children].slice(1).map((card) => card.textContent)).toEqual(['Candidates2', 'Unreviewed1', 'Confirmed1', 'Coverage issues1 · Review'])
  expect(await screen.findByRole('region', { name: 'Case details' })).toHaveTextContent('Last-known locationCam001')
  fireEvent.click(await screen.findByRole('button', { name: 'Cameras' }))
  fireEvent.click(screen.getByRole('button', { name: 'Play Cam001 recording' }))
  expect(screen.getByRole('group', { name: 'Jump to a sighting' })).toHaveTextContent('1 10:00:20')
  fireEvent.click(screen.getByRole('button', { name: 'Close dialog' }))
  fireEvent.click(screen.getByRole('button', { name: 'Case report' }))
  fireEvent.change(screen.getByLabelText(/Notes for this report/), { target: { value: 'Near the loading area' } })
  expect(within(screen.getByRole('article')).getByText('Near the loading area')).toBeInTheDocument()
})

it('asks for a case title and suggests times to the second', async () => {
  setup(true)
  await screen.findByRole('button', { name: 'Create demo case' })
  fireEvent.click(await screen.findByRole('button', { name: 'New case' }))
  expect(screen.getByLabelText('Case title')).toBeRequired()
  expect(screen.getByLabelText('Last-known time')).toHaveValue('10:00:00')
  expect(screen.getByLabelText('Search end time')).toHaveValue('10:01:00')
})

it('fills the local demo account on request', async () => {
  setup(true, false)
  fireEvent.click(await screen.findByRole('button', { name: 'Fill credentials' }))
  expect(screen.getByLabelText('Username')).toHaveValue('operator')
})

it('hides every demo shortcut on a real server', async () => {
  setup(false)
  fireEvent.click(await screen.findByRole('button', { name: /Woman in red dress/ }))
  await screen.findByRole('region', { name: 'Case details' })
  expect(screen.queryByRole('button', { name: 'Cameras' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'All cases' }))
  expect(screen.queryByRole('button', { name: 'Create demo case' })).toBeNull()
})
