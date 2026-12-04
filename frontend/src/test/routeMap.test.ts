import { expect, it } from 'vitest'
import { mapRoute, readableMap } from '../routeMap'

const source = `<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080">
<polyline data-role="inferred-path" points="1,2 3,4" stroke-width="5" stroke-dasharray="10 7"/>
<circle data-role="observed-path" cx="50" cy="60" r="5"/>
<g data-role="camera"><rect x="491" y="294" width="15" height="12"/><path d="M 0 0"/><circle cx="498" cy="300" r="2.5"/><text>Cam001 · video evidence</text></g>
<g data-role="camera"><rect x="11" y="294" width="15" height="12"/><path d="M 0 0"/><circle cx="18" cy="300" r="2.5"/><text>Cam002 · being checked</text></g>
<g data-role="route-status"><text>Status</text></g><g data-role="legend"><text>Legend</text></g></svg>`
const parse = (text?: string) => new DOMParser().parseFromString(text!, 'image/svg+xml')

it('enlarges markers without moving them or the route', () => {
  const doc = parse(readableMap(source, 2))
  const dot = doc.querySelector('[data-role="observed-path"]')!
  expect([dot.getAttribute('cx'), dot.getAttribute('cy'), dot.getAttribute('r')]).toEqual(['50', '60', '8'])
  const line = doc.querySelector('[data-role="inferred-path"]')!
  expect([line.getAttribute('points'), line.getAttribute('stroke-width')]).toEqual(['1,2 3,4', '5'])
  const cameras = [...doc.querySelectorAll('[data-role="camera"]')]
  expect(cameras[0].getAttribute('transform')).toBe('translate(500 300) scale(2) translate(-500 -300)')
  expect(cameras.map((camera) => camera.textContent)).toEqual(['Cam001', 'Cam002 · being checked'])
  // The second camera sits at the left edge, so its name goes on the right.
  expect(cameras.map((camera) => Number(camera.lastElementChild!.getAttribute('x')) > [500, 20][cameras.indexOf(camera)])).toEqual([false, true])
  expect(doc.querySelector('[data-role="legend"], [data-role="route-status"]')).toBeNull()
})

it('leaves content it does not recognise to the original image', () => {
  expect(readableMap('not svg', 2)).toBeUndefined()
})

it('numbers sightings as in the list, trims the estimated path and drops the icon', () => {
  const at = (x: number, y: number, floor_id = 'F1') => ({ t_in: '', projected_trajectory: [{ x, y, floor_id }] })
  const route = mapRoute({
    visits: [at(100, 100), at(400, 100), at(1, 1, 'F2'), at(400, 500), at(400, 504)],
    observed_gaps: [{ t_from: '2026-01-01T00:00:00Z', t_to: '2026-01-01T00:00:09Z', geometry: { floor_id: 'F1', points: [[100, 120], [400, 120]] } }],
  }, 'F1')
  const doc = parse(readableMap(`<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080">
    <polyline data-role="inferred-path" data-from="2026-01-01T00:00:00+00:00" data-to="2026-01-01T00:00:09+00:00" points="0,120 900,120"/>
    <g data-role="last-confirmed-position"><circle cx="400" cy="504" r="12"/><path d="M 0 0"/><text>Last confirmed position</text></g></svg>`, 1, route))
  const badges = [...doc.querySelectorAll('[data-role="sighting-number"]')]
  expect(badges.map((badge) => badge.textContent)).toEqual(['1', '2', '4', '5'])
  expect(badges[0].getAttribute('transform')).toBe('translate(100 100) scale(1)')
  // Sightings 4 and 5 are almost on top of each other, so their numbers move apart.
  const y = (badge: Element) => Number(/translate\(\S+ (\S+)\)/.exec(badge.getAttribute('transform')!)![1])
  expect(y(badges[3]) - y(badges[2])).toBeGreaterThan(20)
  // No line is drawn across the sighting on another floor.
  expect(doc.querySelectorAll('[data-role="sighting-order"]')).toHaveLength(2)
  expect(doc.querySelector('[data-role="inferred-path"]')!.getAttribute('points')).toBe('100,120 400,120')
  expect(doc.querySelector('[data-role="last-confirmed-position"] path')).toBeNull()
})

it('can hide the estimate without removing sightings', () => {
  const doc = parse(readableMap(source, 2, { steps: [], gaps: [], hideEstimate: true }))
  expect(doc.querySelector('[data-role="inferred-path"]')).toBeNull()
  expect(doc.querySelector('[data-role="observed-path"]')).not.toBeNull()
})
