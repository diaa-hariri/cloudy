import createJustifiedLayout from 'justified-layout'

// Justified rows (Flickr's justified-layout, which Immich ships next to its WebAssembly port of the same
// algorithm): boxes keep their aspect ratios, rows fill the width, spacing is the gap between boxes and
// rows. The result is a flat Float32Array [top, left, width, height] per box, cheap to keep and to search.
export interface Justified {
  width: number
  height: number
  boxes: Float32Array
}

export interface JustifiedOptions {
  rowWidth: number
  rowHeight: number
  spacing: number
  // How far a row may stray from rowHeight to fill the width. This library's own default, 0.25: measured,
  // it keeps rows within about 15 % of the target (Immich passes 0.5 to its WebAssembly port, whose
  // tolerance means something narrower; with this library 0.5 lets rows grow to 1.6 times the target).
  tolerance?: number
}

export function justify(ratios: ArrayLike<number>, o: JustifiedOptions): Justified {
  const n = ratios.length
  if (!n || o.rowWidth <= 0) return { width: 0, height: 0, boxes: new Float32Array(0) }
  const input = Array.from(ratios, (r) => (Number.isFinite(r) && r > 0 ? Math.min(Math.max(r, 0.2), 6) : 1))
  const g = createJustifiedLayout(input, {
    containerWidth: o.rowWidth,
    containerPadding: 0,
    boxSpacing: o.spacing,
    targetRowHeight: o.rowHeight,
    targetRowHeightTolerance: o.tolerance ?? 0.25,
  })
  const boxes = new Float32Array(n * 4)
  let width = 0
  g.boxes.forEach((b, i) => {
    boxes[i * 4] = b.top
    boxes[i * 4 + 1] = b.left
    boxes[i * 4 + 2] = b.width
    boxes[i * 4 + 3] = b.height
    width = Math.max(width, b.left + b.width)
  })
  return { width: Math.ceil(width), height: Math.ceil(g.containerHeight), boxes }
}

// First box whose bottom is below y (boxes are in row order, so tops never decrease).
export function firstBelow(boxes: Float32Array, y: number) {
  let lo = 0
  let hi = boxes.length / 4
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (boxes[mid * 4]! + boxes[mid * 4 + 3]! < y) lo = mid + 1
    else hi = mid
  }
  return lo
}

// First box whose top is below y.
export function firstStartingBelow(boxes: Float32Array, y: number) {
  let lo = 0
  let hi = boxes.length / 4
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (boxes[mid * 4]! < y) lo = mid + 1
    else hi = mid
  }
  return lo
}

export const ratioOf = (a: { width: number; height: number }) => (a.width > 0 && a.height > 0 ? a.width / a.height : 1)
