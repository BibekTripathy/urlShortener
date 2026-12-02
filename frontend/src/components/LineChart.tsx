import type { DayCount } from '../api'

const W = 600
const H = 180
const PAD = { top: 12, right: 8, bottom: 22, left: 32 }

/** "2026-12-02" -> "Dec 2", parsed as UTC so the label never shifts a day. */
const fmtDay = (iso: string) =>
  new Date(`${iso}T00:00:00Z`).toLocaleDateString(undefined, { month: 'short', day: 'numeric', timeZone: 'UTC' })

/** Clicks per day as an inline SVG line chart (no chart library). */
export function LineChart({ data }: { data: DayCount[] }) {
  if (data.length === 0) return null
  const max = Math.max(1, ...data.map((d) => d.count))
  const innerW = W - PAD.left - PAD.right
  const innerH = H - PAD.top - PAD.bottom
  const x = (i: number) => PAD.left + (data.length === 1 ? innerW / 2 : (i * innerW) / (data.length - 1))
  const y = (v: number) => PAD.top + innerH - (v / max) * innerH
  const pts = data.map((d, i) => `${x(i).toFixed(1)},${y(d.count).toFixed(1)}`)
  const base = (PAD.top + innerH).toFixed(1)
  const area = `M${x(0).toFixed(1)},${base} L${pts.join(' L')} L${x(data.length - 1).toFixed(1)},${base} Z`
  const total = data.reduce((n, d) => n + d.count, 0)
  const first = data[0]
  const last = data[data.length - 1]

  return (
    <svg className="chart" viewBox={`0 0 ${W} ${H}`} role="img"
      aria-label={`Clicks per day from ${first.date} to ${last.date}: ${total} total, peak ${max}`}>
      <line className="grid" x1={PAD.left} x2={W - PAD.right} y1={y(max)} y2={y(max)} />
      <line className="axis" x1={PAD.left} x2={W - PAD.right} y1={base} y2={base} />
      <text className="tick" x={PAD.left - 6} y={y(max) + 4} textAnchor="end">{max}</text>
      <text className="tick" x={PAD.left - 6} y={Number(base) + 4} textAnchor="end">0</text>
      <path className="area" d={area} />
      <polyline className="line" points={pts.join(' ')} />
      {data.map((d, i) => (
        <circle key={d.date} className="dot" cx={x(i)} cy={y(d.count)} r={data.length > 31 ? 0 : 2.5}
          data-testid="chart-point">
          <title>{`${fmtDay(d.date)}: ${d.count}`}</title>
        </circle>
      ))}
      <text className="tick" x={x(0)} y={H - 6} textAnchor="start">{fmtDay(first.date)}</text>
      <text className="tick" x={x(data.length - 1)} y={H - 6} textAnchor="end">{fmtDay(last.date)}</text>
    </svg>
  )
}
