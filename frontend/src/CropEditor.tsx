import { useRef, type PointerEvent, type ReactNode } from 'react'
import { cropFromDrag, type DragMode, type Point } from './crop'

const corners = ['nw', 'ne', 'sw', 'se'] as const

// Pointer shortcut for the crop fields, which remain the keyboard-accessible control.
export function CropEditor({ crop, change, disabled, children }: {
  crop: number[]; change: (crop: number[]) => void; disabled: boolean; children: ReactNode
}) {
  const frame = useRef<HTMLDivElement>(null)
  const drag = useRef<{ mode: DragMode; crop: number[]; from: Point }>(undefined)
  const [left, top, right, bottom] = crop
  const valid = left < right && top < bottom
  const full = left <= 0 && top <= 0 && right >= 100 && bottom >= 100

  function point(event: PointerEvent): Point {
    const box = frame.current!.getBoundingClientRect()
    return { x: (event.clientX - box.left) / box.width * 100, y: (event.clientY - box.top) / box.height * 100 }
  }
  function start(event: PointerEvent<HTMLDivElement>) {
    if (disabled || event.button !== 0 || !frame.current?.clientWidth || !frame.current.clientHeight) return
    const from = point(event)
    const corner = (event.target as HTMLElement).dataset.corner as DragMode | undefined
    const inside = from.x > left && from.x < right && from.y > top && from.y < bottom
    drag.current = { mode: corner ?? (inside && !full ? 'move' : 'draw'), crop, from }
    event.currentTarget.setPointerCapture(event.pointerId)
    event.preventDefault()
  }
  function move(event: PointerEvent<HTMLDivElement>) {
    if (drag.current) change(cropFromDrag(drag.current.mode, drag.current.crop, drag.current.from, point(event)))
  }
  const stop = () => { drag.current = undefined }

  return <div className="crop-editor" ref={frame} onPointerDown={start} onPointerMove={move} onPointerUp={stop} onPointerCancel={stop}>
    {children}
    {valid && <div className="crop-box" aria-hidden="true"
      style={{ left: left + '%', top: top + '%', width: right - left + '%', height: bottom - top + '%' }}>
      {!full && corners.map((corner) => <span key={corner} data-corner={corner} className={'crop-handle ' + corner}/>)}
    </div>}
  </div>
}
