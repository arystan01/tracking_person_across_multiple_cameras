import type { RouteHypothesis } from './controls'

type Point = { x: number; y: number }
export type MapRoute = {
  /** `step` is the number shown in the Route sightings list. */
  steps: { step: number; first: Point; last: Point }[]
  gaps: { from: number; to: number; points: [number, number][] }[]
  hideEstimate?: boolean
}

export function mapRoute(hypothesis: RouteHypothesis | null | undefined, floor: string | undefined): MapRoute {
  return {
    steps: (hypothesis?.visits ?? []).flatMap((visit, index) => {
      const points = (visit.projected_trajectory ?? []).filter((point) => point.floor_id === floor).map(({ x, y }) => ({ x, y }))
      return points.length ? [{ step: index + 1, first: points[0], last: points[points.length - 1] }] : []
    }),
    gaps: (hypothesis?.observed_gaps ?? []).flatMap(({ t_from, t_to, geometry }) =>
      t_from && t_to && geometry?.floor_id === floor && (geometry?.points?.length ?? 0) > 1
        ? [{ from: Date.parse(t_from), to: Date.parse(t_to), points: geometry!.points! }] : []),
  }
}

export type MapArea = { x: number; y: number; width: number; height: number }

/** The part of a floor around the route, for a printed map that cannot be zoomed. */
export function routeBounds({ steps }: MapRoute, width: number, height: number): MapArea {
  const points = steps.flatMap(({ first, last }) => [first, last])
  if (!points.length) return { x: 0, y: 0, width, height }
  const [xs, ys] = [points.map(({ x }) => x), points.map(({ y }) => y)]
  const [left, right, top, bottom] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)]
  // Keep a 16:9 shape with room for name tags and nearby cameras.
  const wide = Math.min(width, Math.max(right - left + 400, (bottom - top + 260) * 16 / 9))
  const tall = Math.min(height, wide * 9 / 16)
  const place = (middle: number, size: number, limit: number) => Math.max(0, Math.min(limit - size, middle - size / 2))
  return { x: place((left + right) / 2, wide, width), y: place((top + bottom) / 2, tall, height), width: wide, height: tall }
}

/** Move overlapping number badges apart; the dots themselves stay where Routing put them. */
function spread(points: Point[], distance: number) {
  const placed = points.map((point) => ({ ...point }))
  for (let round = 0; round < 60; round++) for (let a = 0; a < placed.length; a++) for (let b = a + 1; b < placed.length; b++) {
    let [dx, dy] = [placed[b].x - placed[a].x, placed[b].y - placed[a].y]
    const length = Math.hypot(dx, dy)
    if (length >= distance) continue
    if (length < .01) [dx, dy] = [Math.cos(b), Math.sin(b)]
    const push = (distance - length) / 2 / (length < .01 ? 1 : length)
    placed[a].x -= dx * push; placed[a].y -= dy * push
    placed[b].x += dx * push; placed[b].y += dy * push
  }
  return placed
}

const NS = 'http://www.w3.org/2000/svg'
const number = (element: Element | null, name: string) => Number(element?.getAttribute(name) ?? 0)

/**
 * Restyle Routing's SVG for the screen. Markers, lines and labels are drawn in map pixels, so a large
 * floor plan makes them unreadable. `unit` is the number of map pixels per screen pixel.
 * Every position and path comes from Routing. Returns undefined if this is not a Routing map.
 */
export function readableMap(source: string, unit: number, route: MapRoute = { steps: [], gaps: [] }, area?: MapArea): string | undefined {
  const doc = new DOMParser().parseFromString(source, 'image/svg+xml')
  const svg = doc.documentElement
  if (svg.localName !== 'svg' || doc.querySelector('parsererror')) return undefined
  const width = number(svg, 'width')
  const all = (role: string) => [...svg.querySelectorAll('[data-role="' + role + '"]')]
  const set = (element: Element, values: Record<string, string | number>) =>
    Object.entries(values).forEach(([name, value]) => element.setAttribute(name, String(value)))
  const scaleAt = (element: Element, x: number, y: number, scale: number) =>
    element.setAttribute('transform', `translate(${x} ${y}) scale(${scale}) translate(${-x} ${-y})`)

  // The page shows the legend, status and KST times beside the map.
  for (const role of ['legend', 'route-status']) all(role).forEach((element) => element.remove())

  // Routing draws whole walkway sections; its trimmed geometry stops level with the sightings.
  all('inferred-path').forEach((line) => {
    const gap = route.gaps.find(({ from, to }) =>
      from === Date.parse(line.getAttribute('data-from') ?? '') && to === Date.parse(line.getAttribute('data-to') ?? ''))
    if (gap) line.setAttribute('points', gap.points.map((point) => point.join(',')).join(' '))
  })

  all('observed-path').forEach((line) => {
    if (line.localName === 'circle') {
      set(line, { r: 4 * unit, fill: mapColours.observed, stroke: '#fff', 'stroke-width': 1.5 * unit })
      return
    }
    const outline = line.cloneNode() as Element
    outline.removeAttribute('data-role')
    set(outline, { stroke: '#0f172a', 'stroke-opacity': .55, 'stroke-width': 8 * unit })
    line.before(outline)
    set(line, { stroke: mapColours.observed, 'stroke-width': 5 * unit })
  })
  // The estimate is background information, so it is fainter than the sightings. One group keeps
  // overlapping sections from adding up to a solid line.
  const estimates = [...all('inferred-path'), ...all('alternative-path')]
  if (route.hideEstimate) estimates.forEach((line) => line.remove())
  else if (estimates.length) {
    const group = doc.createElementNS(NS, 'g')
    set(group, { 'data-role': 'estimated-route', opacity: .85 })
    estimates[0].before(group)
    estimates.forEach((line) => {
      const dash = line.getAttribute('data-role') === 'alternative-path' ? [3, 6] : [6, 6]
      set(line, { fill: 'none', stroke: mapColours.inferred, 'stroke-width': 2.5 * unit, 'stroke-dasharray': dash.map((part) => part * unit).join(' ') })
      group.append(line)
    })
  }

  // A dark name tag beside the marker, on the side with more room.
  const tag = (marker: Element, text: string, x: number, y: number, gap: number, scale: number) => {
    const size = text.length * 7.3 + 14
    const left = x < width / 2 ? x - (gap + size) * scale > 0 : x + (gap + size) * scale > width
    const start = left ? x - gap - size : x + gap
    const box = doc.createElementNS(NS, 'rect')
    set(box, { x: start, y: y - 10.5, width: size, height: 21, rx: 5, fill: '#151e28', 'fill-opacity': .92 })
    const label = doc.createElementNS(NS, 'text')
    set(label, { x: start + size / 2, y: y + 4.5, 'text-anchor': 'middle', style: 'font-size:13px;font-weight:650;fill:#f2f7fc;stroke:none' })
    label.textContent = text
    marker.querySelector('text')?.remove()
    marker.append(box, label)
  }
  all('camera').forEach((camera) => {
    const lens = camera.querySelector('circle')
    const [x, y] = [number(lens, 'cx') + 2, number(lens, 'cy')]
    const name = (camera.querySelector('text')?.textContent ?? '').replace(' · video evidence', '')
    const icon = doc.createElementNS(NS, 'g')
    icon.append(...[...camera.children].filter((child) => child.localName !== 'text'))
    camera.prepend(icon)
    scaleAt(icon, x, y, 1.35)
    icon.querySelectorAll('rect, path').forEach((shape) => shape.setAttribute('fill', mapColours.camera))
    tag(camera, name, x, y, 19, unit)
    scaleAt(camera, x, y, unit)
  })
  const add = (name: string, values: Record<string, string | number>, text?: string) => {
    const element = doc.createElementNS(NS, name)
    set(element, values)
    if (text) element.textContent = text
    svg.append(element)
    return element
  }
  const { steps } = route
  steps.slice(1).forEach((next, index) => {
    const previous = steps[index]
    if (next.step !== previous.step + 1) return
    const [from, to] = [previous.last, next.first]
    const ends = { x1: from.x, y1: from.y, x2: to.x, y2: to.y, 'stroke-linecap': 'round' }
    add('line', { ...ends, stroke: '#0f172a', 'stroke-width': 5.5 * unit })
    add('line', { ...ends, 'data-role': 'sighting-order', stroke: '#fff', 'stroke-width': 2.5 * unit })
  })
  const badges = spread(steps.map(({ first }) => first), 21 * unit)
  // Arrows sit on top of every line, and only where there is room between two badges.
  steps.slice(1).forEach((next, index) => {
    const [from, to] = [steps[index].last, next.first]
    if (next.step !== steps[index].step + 1 || Math.hypot(to.x - from.x, to.y - from.y) < 32 * unit) return
    const angle = Math.atan2(to.y - from.y, to.x - from.x) * 180 / Math.PI
    add('path', {
      d: 'M-5 -6L7 0L-5 6Z', fill: '#fff', stroke: '#0f172a', 'stroke-width': 1.5,
      transform: `translate(${(from.x + to.x) / 2} ${(from.y + to.y) / 2}) rotate(${angle}) scale(${unit})`,
    })
  })
  const marker = all('last-confirmed-position')[0]
  const ring = marker?.querySelector('circle')
  const last = ring && { x: number(ring, 'cx'), y: number(ring, 'cy') }
  // The last sighting is highlighted in place of a separate icon that would cover the route.
  const final = last ? steps.findIndex(({ first }) => Math.hypot(first.x - last.x, first.y - last.y) < 2 * unit) : -1
  steps.forEach(({ first }, index) => {
    const { x, y } = badges[index]
    if (Math.hypot(x - first.x, y - first.y) > 5 * unit) {
      add('line', { x1: x, y1: y, x2: first.x, y2: first.y, stroke: '#0f172a', 'stroke-width': 1.5 * unit })
      add('circle', { cx: first.x, cy: first.y, r: 3 * unit, fill: mapColours.observed, stroke: '#fff', 'stroke-width': unit })
    }
  })
  steps.forEach(({ step }, index) => {
    const badge = add('g', { 'data-role': 'sighting-number', transform: `translate(${badges[index].x} ${badges[index].y}) scale(${unit})` })
    const highlighted = index === final
    badge.append(
      add('circle', { r: 9, fill: highlighted ? mapColours.last : mapColours.observed, stroke: highlighted ? '#fff' : '#0f172a', 'stroke-width': highlighted ? 2.5 : 1.5 }),
      add('text', { y: 4.2, 'text-anchor': 'middle', style: 'font-size:12px;font-weight:750;stroke:none;fill:' + (highlighted ? '#fff' : '#0f172a') }, String(step)),
    )
  })
  if (marker && last) {
    const at = final < 0 ? last : badges[final]
    marker.replaceChildren()
    if (final < 0) {
      const dot = doc.createElementNS(NS, 'circle')
      set(dot, { cx: at.x, cy: at.y, r: 7, fill: mapColours.last, stroke: '#fff', 'stroke-width': 2.5 })
      marker.append(dot)
    }
    tag(marker, 'Last confirmed', at.x, at.y, 15, unit)
    scaleAt(marker, at.x, at.y, unit)
    svg.append(marker)
  }
  all('blind-node').forEach((node) => {
    const box = node.querySelector('rect')
    scaleAt(node, number(box, 'x') + 8, number(box, 'y') + 8, unit)
  })
  all('inter-floor').forEach((node) => {
    const dot = node.querySelector('circle')
    scaleAt(node, number(dot, 'cx'), number(dot, 'cy'), unit)
  })
  all('gap-label').forEach((label) => scaleAt(label, number(label, 'x') - 11, number(label, 'y') - 24, unit))
  if (area) set(svg, { viewBox: [area.x, area.y, area.width, area.height].join(' '), width: area.width, height: area.height })
  return new XMLSerializer().serializeToString(doc)
}

export const mapColours = { observed: '#22b8dc', inferred: '#ea7a0c', area: '#a78bfa', camera: '#2563eb', last: '#dc2626' }
