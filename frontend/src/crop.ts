// Crop edges are percentages of the rotated photo: [left, top, right, bottom].
export const fullCrop = [0, 0, 100, 100]
export type Point = { x: number; y: number }
export type DragMode = 'draw' | 'move' | 'nw' | 'ne' | 'sw' | 'se'

const minSize = 5
const clamp = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value))

export function cropFromDrag(mode: DragMode, crop: number[], from: Point, to: Point) {
  const [left, top, right, bottom] = crop
  const x = clamp(to.x, 0, 100)
  const y = clamp(to.y, 0, 100)
  if (mode === 'draw') {
    const next = [Math.min(from.x, x), Math.min(from.y, y), Math.max(from.x, x), Math.max(from.y, y)].map(Math.round)
    // Treat a click or tiny drag as accidental.
    return next[2] - next[0] < minSize || next[3] - next[1] < minSize ? crop : next
  }
  if (mode === 'move') {
    const dx = Math.round(clamp(to.x - from.x, -left, 100 - right))
    const dy = Math.round(clamp(to.y - from.y, -top, 100 - bottom))
    return [left + dx, top + dy, right + dx, bottom + dy]
  }
  return [
    mode.endsWith('w') ? Math.round(clamp(x, 0, Math.max(0, right - minSize))) : left,
    mode.startsWith('n') ? Math.round(clamp(y, 0, Math.max(0, bottom - minSize))) : top,
    mode.endsWith('e') ? Math.round(clamp(x, Math.min(100, left + minSize), 100)) : right,
    mode.startsWith('s') ? Math.round(clamp(y, Math.min(100, top + minSize), 100)) : bottom,
  ]
}
