import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { usePoll } from './api'
import { fmt } from './format'
import type { Tokens } from './theme'

interface Reason { code: string; label: string; planned: boolean; count: number; minutes: number; by_machine: Record<string, number> }
interface Data {
  label: string
  machines: { id: number; name: string; minutes: number }[]
  reasons: Reason[]
  no_comm_minutes: number
}

const COLORS = ['series-1', 'series-2', 'series-3', 'series-4', 'series-5', 'series-6'] as const
const OUTRAS = 'Outras máquinas'
const MAX_REASONS = 8
const horas = (min: number) => (min >= 90 ? `${fmt(min / 60, 1)} h` : `${fmt(min, 0)} min`)

/** Tempo parado da fábrica por motivo, com cada barra dividida pelas máquinas que pararam. */
export function FactoryStops({ query, tokens }: { query: string; tokens: Tokens }) {
  const { data, error } = usePoll<Data>(`/api/compare/stops?${query}`, 60000)
  if (error) return <div className="panel"><p className="chen-warn">Não consegui carregar as paradas da fábrica.</p></div>
  if (!data) return <div className="panel"><p className="muted small">Carregando as paradas da fábrica…</p></div>

  const withStops = data.machines.filter((m) => m.minutes > 0)
  const top = withStops.slice(0, COLORS.length)
  const rest = withStops.slice(COLORS.length)
  const reasons = data.reasons.slice(0, MAX_REASONS)
  const rows = reasons.map((r) => {
    const row: Record<string, number | string> = { motivo: r.planned ? `${r.label} (planejada)` : r.label }
    for (const m of top) row[m.name] = r.by_machine[String(m.id)] ?? 0
    if (rest.length) row[OUTRAS] = rest.reduce((s, m) => s + (r.by_machine[String(m.id)] ?? 0), 0)
    return row
  })
  const total = data.reasons.reduce((s, r) => s + r.minutes, 0)
  const naoPlanejada = data.reasons.filter((r) => !r.planned).reduce((s, r) => s + r.minutes, 0)
  const axis = { stroke: tokens['ink-3'], fontSize: 12 }

  return (
    <section className="panel">
      <h3>Paradas da fábrica por motivo</h3>
      <p className="muted small" style={{ margin: '0 0 8px' }}>
        {horas(total)} parado no total ({horas(naoPlanejada)} sem ser planejado) · {data.label.toLowerCase()} · cada cor é uma máquina
        {data.no_comm_minutes > 0 && <> · fora do gráfico: {horas(data.no_comm_minutes)} sem comunicação (máquina fora da rede)</>}
      </p>
      {rows.length === 0 ? <p className="muted small">Nenhuma parada no período.</p> : (
        <ResponsiveContainer width="100%" height={Math.max(220, rows.length * 38 + 60)}>
          <BarChart data={rows} layout="vertical" margin={{ top: 4, right: 16, left: 8, bottom: 4 }}>
            <CartesianGrid stroke={tokens.grid} horizontal={false} />
            <XAxis type="number" tick={axis} stroke={tokens.rule} tickFormatter={(v: number) => horas(v)} />
            <YAxis type="category" dataKey="motivo" tick={axis} stroke={tokens.rule} width={210} />
            <Tooltip contentStyle={{ background: tokens.panel, border: `1px solid ${tokens.rule}`, borderRadius: 8 }}
              labelStyle={{ color: tokens.ink }} formatter={(v, n) => [horas(Number(v)), n]} />
            <Legend itemSorter={null} wrapperStyle={{ fontSize: 12 }} />
            {top.map((m, i) => (
              <Bar key={m.id} isAnimationActive={false} dataKey={m.name} stackId="s" fill={tokens[COLORS[i]]} />
            ))}
            {rest.length > 0 && <Bar isAnimationActive={false} dataKey={OUTRAS} stackId="s" fill={tokens['ink-3']} />}
          </BarChart>
        </ResponsiveContainer>
      )}
      {data.reasons.length > MAX_REASONS && <p className="muted small">Mostrando os {MAX_REASONS} motivos com mais tempo parado.</p>}
    </section>
  )
}
