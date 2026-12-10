import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeAll, expect, it, vi } from 'vitest'
import { CaseCommandDialog } from '../CaseCommandDialog'
import { CaseList } from '../CaseList'
import { App } from '../App'
import { cropFromDrag, fullCrop } from '../crop'
import { Controls, type CaseSummary, type SiteCatalog } from '../controls'

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
})
afterEach(() => { cleanup(); vi.restoreAllMocks() })

const item = (case_id: string, lifecycle: string, created_at: string, target_id = case_id): CaseSummary => ({
  case_id, target_id, lifecycle, created_at, updated_at: created_at,
  site_id: 'warehouse', site_version: 'v1', revision: 1, route_revision: 0,
})
const sites = [{ site_id: 'warehouse', site_version: 'v1', display_name: 'NVIDIA Warehouse', timezone: 'Asia/Seoul', cameras: [], zones: [] }]

it('lists newest cases first, with readable names and creation dates', () => {
  const open = vi.fn()
  render(<CaseList error="" open={open} sites={sites} cases={[
    item('old', 'SAVED', '2026-01-01T00:00:00Z'),
    item('case-1234abcd-0000-4000-8000-000000000000', 'SEARCHING', '2026-01-02T00:00:00Z', 'target-aaaaaaaa-0000-4000-8000-000000000000'),
  ]}/>)
  const rows = screen.getAllByRole('button', { name: /Created/ })
  expect(rows[0]).toHaveTextContent('Case 1234abcd')
  expect(rows[0]).toHaveTextContent('NVIDIA Warehouse · Created 2 Jan 2026, 09:00:00 KST')
  fireEvent.click(rows[0])
  expect(open).toHaveBeenCalledWith('case-1234abcd-0000-4000-8000-000000000000')
})

it('filters cases by status and search text', () => {
  render(<CaseList error="" open={vi.fn()} sites={sites} cases={[
    item('red-dress', 'SAVED', '2026-01-01T00:00:00Z'), item('blue-shirt', 'SEARCHING', '2026-01-02T00:00:00Z'),
  ]}/>)
  fireEvent.click(screen.getByRole('button', { name: 'Active 1' }))
  expect(screen.queryByRole('button', { name: /red-dress/ })).not.toBeInTheDocument()
  fireEvent.change(screen.getByRole('textbox', { name: 'Search cases' }), { target: { value: 'red' } })
  expect(screen.getByText('No cases match this view.')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'All 1' }))
  expect(screen.getByRole('button', { name: /red-dress/ })).toBeInTheDocument()
})

it('requires acknowledgement before deleting, but not before closing', () => {
  const confirm = vi.fn()
  const props = { caseId: 'case-1', busy: false, error: '', close: vi.fn(), confirm }
  const { unmount } = render(<CaseCommandDialog {...props} action="DELETE"/>)
  const remove = screen.getByRole('button', { name: 'Delete case' })
  expect(remove).toBeDisabled()
  expect(screen.getByText(/Audit records are kept/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(remove)
  expect(confirm).toHaveBeenCalledWith('DELETE')
  unmount()
  render(<CaseCommandDialog {...props} action="CLOSE"/>)
  expect(screen.getByRole('button', { name: 'Confirm' })).toBeEnabled()
})

it('turns drags into bounded whole-percent crops', () => {
  expect(cropFromDrag('draw', fullCrop, { x: 60.4, y: 80 }, { x: 20.2, y: -15 })).toEqual([20, 0, 60, 80])
  expect(cropFromDrag('draw', fullCrop, { x: 50, y: 50 }, { x: 51, y: 51 })).toBe(fullCrop)
  expect(cropFromDrag('move', [20, 20, 60, 60], { x: 30, y: 30 }, { x: 95, y: 5 })).toEqual([60, 0, 100, 40])
  expect(cropFromDrag('se', [20, 20, 60, 60], { x: 60, y: 60 }, { x: 5, y: 90 })).toEqual([20, 20, 25, 90])
  expect(cropFromDrag('nw', [20, 20, 60, 60], { x: 20, y: 20 }, { x: 10, y: 99 })).toEqual([10, 55, 60, 60])
})

it('selects the published recording and its camera list when starting a case', async () => {
  vi.spyOn(Controls.prototype, 'session').mockResolvedValue({
    user: { user_id: 'root', username: 'root', role: 'ROOT', permissions: ['*'], must_change_password: false },
    csrf_token: 'test', expires_at: new Date(Date.now() + 60_000).toISOString(),
  })
  vi.spyOn(Controls.prototype, 'cases').mockResolvedValue([])
  const published = (count: 4 | 12): SiteCatalog => ({
    site_id: `nvidia-mtmc-${count}cam`, site_version: `nvidia-${count}cam-v1`,
    display_name: `NVIDIA Warehouse · ${count} cameras`, timezone: 'UTC', zones: [],
    cameras: Array.from({ length: count }, (_, index) => {
      const id = `Cam${String(index + 1).padStart(3, '0')}`
      return { camera_id: id, display_name: id }
    }),
    recording_window: { start: '2026-01-01T00:00:00Z', end: count === 4 ? '2026-01-01T00:01:00Z' : '2026-01-01T00:00:20Z' },
  })
  vi.spyOn(Controls.prototype, 'sites').mockResolvedValue([published(12), published(4)])
  render(<App/>)
  const selector = await screen.findByRole('button', { name: 'New case' })
  await waitFor(() => expect(selector).toBeEnabled())
  fireEvent.click(selector)
  expect(screen.getByLabelText('Search end time')).toHaveValue('09:00:20')
  expect(screen.getByRole('option', { name: 'Cam012' })).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('Site and version'), { target: { value: 'nvidia-mtmc-4cam@nvidia-4cam-v1' } })
  expect(screen.getByLabelText('Search end time')).toHaveValue('09:01:00')
  expect(screen.queryByRole('option', { name: 'Cam012' })).not.toBeInTheDocument()
  expect(screen.getByRole('option', { name: 'Cam004' })).toBeInTheDocument()
})

it('keeps one case details and governance panel when detail arrives after the case view', async () => {
  const summary = item('case-1', 'CLOSED', '2026-01-01T00:00:00Z')
  vi.spyOn(Controls.prototype, 'session').mockResolvedValue({
    user: { user_id: 'root', username: 'root', role: 'ROOT', permissions: ['*'], must_change_password: false },
    csrf_token: 'test', expires_at: new Date(Date.now() + 60_000).toISOString(),
  })
  vi.spyOn(Controls.prototype, 'cases').mockResolvedValue([summary])
  vi.spyOn(Controls.prototype, 'sites').mockResolvedValue(sites)
  vi.spyOn(Controls.prototype, 'view').mockResolvedValue({
    case_id: summary.case_id, lifecycle: 'CLOSED', revision: 1, route_revision: 0,
    done: true, candidates: [], rendered_route_maps: [], search_progress: {},
    errors: [], watch: [], unobserved_windows: [],
  })
  vi.spyOn(Controls.prototype, 'decisions').mockResolvedValue([])
  vi.spyOn(Controls.prototype, 'events').mockResolvedValue([])
  vi.spyOn(Controls.prototype, 'legalHolds').mockResolvedValue([])
  const detail = vi.spyOn(Controls.prototype, 'detail')
  detail.mockImplementationOnce((_, signal) => new Promise((_, reject) => {
    signal?.addEventListener('abort', () => reject(new Error('Superseded detail read')), { once: true })
  }))
  detail.mockResolvedValue({
    ...summary, profile: 'ADULT', params_version: '1', last_known: { time: summary.created_at },
    window: { start: summary.created_at, end: '2026-01-01T00:00:20Z' },
  })
  const errors = vi.spyOn(console, 'error')
  render(<App/>)
  fireEvent.click(await screen.findByRole('button', { name: /case-1.*Created/ }))
  expect(await screen.findByText('Case details', { exact: true })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Refresh workspace' }))
  await waitFor(() => expect(detail).toHaveBeenCalledTimes(3))
  expect(screen.getAllByText('Case details', { exact: true })).toHaveLength(1)
  expect(screen.getAllByRole('heading', { name: 'Review history and governance' })).toHaveLength(1)
  expect(errors.mock.calls.flat().map(String).join(' ')).not.toContain('two children with the same key')
})
