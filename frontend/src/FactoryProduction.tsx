import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { usePoll } from './api'
import { clock, fmt } from './format'
import type { Tokens } from './theme'

interface Data {
  bucket: 'hora' | 'dia'; label: string
  machines: { id: number; name: string; pieces: number }[]
  buckets: { t: number; pieces: Record<string, number> }[]
}

const COLORS = ['series-1', 'series-2', 'series-3', 'series-4', 'series-5', 'series-6'] as const
const OUTRAS = 'Outras máquinas'
const dia = (t: number) => new Date(t * 1000).toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit' })

/** Produção da fábrica ao longo do período, com as barras empilhadas por máquina.
 *  As 6 que mais produziram têm cor própria; o resto vira "Outras máquinas". */
export function FactoryProduction({ query, tokens }: { query: string; tokens: Tokens }) {
  const { data, error } = usePoll<Data>(`/api/compare/production?${query}`, 60000)
  if (error) return <div className="panel"><p className="chen-warn">Não consegui carregar a produção da fábrica.</p></div>
  if (!data) return <div className="panel"><p className="muted small">Carregando a produção da fábrica…</p></div>

  const top = data.machines.slice(0, COLORS.length)
  const rest = data.machines.slice(COLORS.length)
  const rows = data.buckets.map((b) => {
    const row: Record<string, number> = { t: b.t }
    for (const m of top) row[m.name] = b.pieces[String(m.id)] ?? 0
    if (rest.length) row[OUTRAS] = rest.reduce((s, m) => s + (b.pieces[String(m.id)] ?? 0), 0)
    return row
  })
  const tick = (v: number) => (data.bucket === 'dia' ? dia(v) : clock(v))
  const axis = { stroke: tokens['ink-3'], fontSize: 12 }
  const total = data.machines.reduce((s, m) => s + m.pieces, 0)

  return (
    <section className="panel">
      <h3>Produção da fábrica por {data.bucket}</h3>
      <p className="muted small" style={{ margin: '0 0 8px' }}>
        {fmt(total, 0)} peças · {data.label.toLowerCase()} · cada cor é uma máquina
      </p>
      {rows.length === 0 ? <p className="muted small">Nenhuma peça contada no período.</p> : (
        <ResponsiveContainer width="100%" height={280}>
          <BarChart data={rows} margin={{ top: 8, right: 8, left: 8, bottom: 8 }}>
            <CartesianGrid stroke={tokens.grid} vertical={false} />
            <XAxis dataKey="t" tick={axis} stroke={tokens.rule} tickFormatter={tick} minTickGap={16} />
            <YAxis tick={axis} stroke={tokens.rule} tickFormatter={(v: number) => fmt(v, 0)} width={60} allowDecimals={false} />
            <Tooltip contentStyle={{ background: tokens.panel, border: `1px solid ${tokens.rule}`, borderRadius: 8 }}
              labelStyle={{ color: tokens.ink }} labelFormatter={(v) => tick(Number(v))}
              formatter={(v, n) => [`${fmt(Number(v), 0)} peças`, n]} />
            <Legend itemSorter={null} wrapperStyle={{ fontSize: 12 }} />
            {top.map((m, i) => (
              <Bar key={m.id} isAnimationActive={false} dataKey={m.name} stackId="f" fill={tokens[COLORS[i]]} />
            ))}
            {rest.length > 0 && <Bar isAnimationActive={false} dataKey={OUTRAS} stackId="f" fill={tokens['ink-3']} />}
          </BarChart>
        </ResponsiveContainer>
      )}
    </section>
  )
}
