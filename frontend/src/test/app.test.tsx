import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { App } from '../App'
import { Controls, type CaseView } from '../controls'

afterEach(() => { cleanup(); vi.restoreAllMocks() })

const view: CaseView = {
  case_id: 'case-1', lifecycle: 'SEARCHING', mode: 'CATCHING_UP', revision: 1, route_revision: 1,
  done: false, candidates: [], rendered_route_maps: [], search_progress: {}, watch: [], unobserved_windows: [], errors: [],
}
const summary = {
  case_id: 'case-1', target_id: 'red-dress', site_id: 'site', site_version: 'v1', lifecycle: 'SEARCHING',
  created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z', revision: 1, route_revision: 1,
}

it('keeps one copy of each case section as the case refreshes and closes', async () => {
  const errors = vi.spyOn(console, 'error').mockImplementation(() => {})
  const user = { user_id: 'u', username: 'operator', role: 'OPERATOR' as const, permissions: ['case.read'], must_change_password: false }
  vi.spyOn(Controls.prototype, 'session').mockResolvedValue({ user, expires_at: '2026-01-01T08:00:00Z', csrf_token: 'x' })
  vi.spyOn(Controls.prototype, 'cases').mockResolvedValue([summary])
  vi.spyOn(Controls.prototype, 'detail').mockRejectedValue(new Error('unavailable'))
  vi.spyOn(Controls.prototype, 'events').mockResolvedValue([])
  const load = vi.spyOn(Controls.prototype, 'view').mockResolvedValue(view)
  render(<App/>)
  fireEvent.click(await screen.findByRole('button', { name: /red-dress/ }))
  await screen.findByRole('region', { name: 'Search stages' })
  for (const [revision, lifecycle] of [[2, 'CLOSED'], [3, 'SEARCHING'], [4, 'CLOSED']] as const) {
    load.mockResolvedValue({ ...view, revision, lifecycle })
    fireEvent.click(screen.getByRole('button', { name: 'Refresh workspace' }))
    await waitFor(() => expect(document.querySelector('.case-kicker .tag')?.textContent?.toUpperCase()).toBe(lifecycle))
  }
  expect(screen.getAllByRole('region', { name: 'Search stages' })).toHaveLength(1)
  expect(screen.getAllByRole('heading', { name: 'Review history and governance' })).toHaveLength(1)
  expect(screen.getAllByRole('heading', { name: 'Review queue' })).toHaveLength(1)
  expect(errors.mock.calls.filter(([text]) => String(text).includes('same key'))).toEqual([])
})
