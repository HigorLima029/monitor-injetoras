import { useEffect, useState } from 'react'
import { Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { getJson } from './api'
import { clock, fmt } from './format'
import { read as readTokens, type Tokens } from './theme'

interface Series { key: string; label: string; unit: string; previous: boolean; points: [number, number | null][] }
interface ChartData {
  machine: string; kind: 'line' | 'bar'; hours: number; start: number; end: number
  bucket_seconds: number | null; compare: boolean; series: Series[]
}

const COLORS = ['series-1', 'series-3', 'series-4', 'series-2'] as const
const periodo = (h: number) => (h % 24 === 0 && h > 24 ? `últimos ${h / 24} dias` : `últimas ${h} h`)
const dia = (t: number) => new Date(t * 1000).toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit' })

/** Gráfico que a Senhora Chen montou: variáveis e período escolhidos por ela, dados do histórico da máquina. */
export function FreeChart({ machineId, hours, vars, compare }: { machineId: number; hours: number; vars: string[]; compare: boolean }) {
  const [data, setData] = useState<ChartData | null>(null)
  const [error, setError] = useState('')
  const [t] = useState<Tokens>(() => readTokens())
  const q = `vars=${encodeURIComponent(vars.join(','))}&hours=${hours}${compare ? '&compare=1' : ''}`

  useEffect(() => {
    let alive = true
    getJson<ChartData>(`/api/machines/${machineId}/chart?${q}`)
      .then((d) => { if (alive) setData(d) })
      .catch((e: unknown) => { if (alive) setError(e instanceof Error ? e.message : 'erro') })
    return () => { alive = false }
  }, [machineId, q])

  if (error) return <p className="chen-warn">Não consegui carregar o gráfico: {error}</p>
  if (!data) return <p className="muted small">Carregando o gráfico…</p>

  const axis = { stroke: t['ink-3'], fontSize: 12 }
  const tip = { contentStyle: { background: t.panel, border: `1px solid ${t.rule}`, borderRadius: 8 }, labelStyle: { color: t.ink } }
  const units = [...new Set(data.series.map((s) => s.unit))]
  const keys = [...new Set(data.series.map((s) => s.key))]
  const color = (s: Series) => t[COLORS[keys.indexOf(s.key) % COLORS.length]]
  const long = data.hours > 48
  const fmtT = (v: number) => (long ? dia(v) : clock(v))
  const empty = data.series.every((s) => s.points.length === 0)
  const title = data.series.filter((s) => !s.previous).map((s) => s.label).join(', ')

  // marcas do eixo em horas cheias (ou dias), no máximo ~7
  const step = [1, 2, 3, 4, 6, 12, 24, 48].find((h) => data.hours / h <= 7) ?? 24
  const ticks: number[] = []
  const off = -new Date().getTimezoneOffset() * 60  // alinhar à hora/dia local, não ao UTC
  for (let x = Math.ceil((data.start + off) / (step * 3600)) * step * 3600 - off; x <= data.end; x += step * 3600) ticks.push(x)

  let chart
  if (data.kind === 'bar') {
    const rows = new Map<number, Record<string, number>>()
    data.series.forEach((s, i) => s.points.forEach(([ts, v]) => {
      const r = rows.get(ts) ?? { t: ts }
      r[`s${i}`] = v ?? 0
      rows.set(ts, r)
    }))
    const bucket = data.bucket_seconds ?? 3600
    const tick = (v: number) => (bucket >= 86400 ? dia(v) : clock(v))
    chart = (
      <BarChart data={[...rows.values()].sort((a, b) => a.t - b.t)} margin={{ top: 4, right: 8, left: -12, bottom: 0 }}>
        <CartesianGrid stroke={t.grid} vertical={false} />
        <XAxis dataKey="t" tick={axis} stroke={t.rule} tickFormatter={tick} minTickGap={16} />
        <YAxis tick={axis} stroke={t.rule} allowDecimals={false} />
        <Tooltip {...tip} labelFormatter={(v) => tick(Number(v))} formatter={(v, n) => [`${fmt(Number(v), 0)} ${data.series[Number(String(n).slice(1))]?.unit ?? ''}`, data.series[Number(String(n).slice(1))]?.label ?? n]} />
        {data.compare && <Legend formatter={(n) => data.series[Number(String(n).slice(1))]?.label ?? n} wrapperStyle={{ fontSize: 12 }} />}
        {data.series.map((s, i) => (
          <Bar key={i} isAnimationActive={false} dataKey={`s${i}`} fill={s.previous ? t['ink-3'] : color(s)} radius={[3, 3, 0, 0]} />
        ))}
      </BarChart>
    )
  } else {
    chart = (
      <LineChart margin={{ top: 4, right: units.length > 1 ? 0 : 8, left: -12, bottom: 0 }}>
        <CartesianGrid stroke={t.grid} vertical={false} />
        <XAxis dataKey="t" type="number" domain={[data.start, data.end]} tick={axis} stroke={t.rule} tickFormatter={fmtT} ticks={ticks} allowDuplicatedCategory={false} />
        {units.map((u, i) => (
          <YAxis key={u} yAxisId={u} orientation={i ? 'right' : 'left'} tick={axis} stroke={t.rule} unit={` ${u}`} width={64} domain={['auto', 'auto']} />
        ))}
        <Tooltip {...tip} labelFormatter={(v) => (long ? `${dia(Number(v))} ${clock(Number(v))}` : clock(Number(v)))}
          formatter={(v, _n, item) => {
            const s = data.series.find((x) => x.label === item.name)
            return [`${fmt(Number(v), 1)} ${s?.unit ?? ''}`, item.name]
          }} />
        {(data.series.length > 1) && <Legend wrapperStyle={{ fontSize: 12 }} />}
        {data.series.map((s) => (
          <Line key={s.label} name={s.label} yAxisId={s.unit} isAnimationActive={false} dot={false} type="monotone"
            data={s.points.map(([ts, v]) => ({ t: ts, v }))} dataKey="v" connectNulls
            stroke={color(s)} strokeWidth={s.previous ? 1.5 : 2} strokeDasharray={s.previous ? '5 4' : undefined} />
        ))}
      </LineChart>
    )
  }

  return (
    <div className="panel free-chart">
      <h3>{title}</h3>
      <p className="muted small" style={{ margin: '0 0 8px' }}>
        <b>{data.machine}</b> · {periodo(data.hours)}{data.compare ? ' · comparando com o período anterior' : ''}
      </p>
      {empty ? <p className="muted small">Sem leituras dessas variáveis no período.</p> : (
        <ResponsiveContainer width="100%" height={220}>{chart}</ResponsiveContainer>
      )}
    </div>
  )
}
