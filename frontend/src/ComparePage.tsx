import { ArrowDownRight, ArrowUpRight, Trophy } from 'lucide-react'
import { useMemo, useState } from 'react'
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { usePoll, type ClientRow } from './api'
import { FactoryProduction } from './FactoryProduction'
import { FactoryStops } from './FactoryStops'
import { duration, fmt } from './format'
import type { Tokens } from './theme'

type Period = 'hoje' | '24h' | '7d' | '30d'
const PERIODS: { id: Period; label: string }[] = [
  { id: 'hoje', label: 'Hoje' }, { id: '24h', label: '24 h' }, { id: '7d', label: '7 dias' }, { id: '30d', label: '30 dias' },
]

interface Row {
  id: number; name: string; kind: string; client: string
  pieces: number; bad: number; good: number; scrap_pct: number | null
  oee: number | null; availability: number | null; performance: number | null; quality: number | null
  run_seconds: number; unplanned_stop_seconds: number; planned_stop_seconds: number; cycles: number
  stops: number; top_stop: { reason: string; seconds: number } | null
  avg_cycle: number | null; std_cycle: number | null; mold: string | null; pieces_per_hour: number | null
  coverage: number; warnings: string[]
}
interface Data { period: Period; label: string; start: number; end: number; machines: Row[]; without_history: string[] }

const pct = (v: number | null | undefined, d: 0 | 1 = 1) => (v === null || v === undefined ? '—' : `${fmt(v * 100, d)}%`)
type SortKey = 'oee' | 'pieces' | 'scrap_pct' | 'unplanned_stop_seconds' | 'pieces_per_hour'

/** O que mais puxou o OEE para baixo: o menor dos três componentes. */
function weakest(r: Row): string {
  const parts = [
    { k: 'disponibilidade (paradas)', v: r.availability },
    { k: 'desempenho (ciclo lento)', v: r.performance === null ? null : Math.min(r.performance, 1) },
    { k: 'qualidade (refugo)', v: r.quality },
  ].filter((p) => p.v !== null) as { k: string; v: number }[]
  if (!parts.length) return '—'
  return parts.reduce((a, b) => (b.v < a.v ? b : a)).k
}

export function ComparePage({ tokens, staff }: { tokens: Tokens; staff: boolean }) {
  const [period, setPeriod] = useState<Period>('7d')
  // equipe pode olhar um cliente só; o cliente já recebe só as máquinas dele
  const [clientFilter, setClientFilter] = useState('')
  const clients = usePoll<ClientRow[]>(staff ? '/api/clients' : null, 60000).data ?? []
  const [sort, setSort] = useState<SortKey>('oee')
  const { data, error } = usePoll<Data>(`/api/compare?period=${period}${staff && clientFilter ? `&client_id=${clientFilter}` : ''}`, 30000)

  const rows = useMemo(() => {
    const r = [...(data?.machines ?? [])]
    const val = (x: Row) => (x[sort] ?? -1) as number
    return r.sort((a, b) => (sort === 'scrap_pct' || sort === 'unplanned_stop_seconds' ? val(a) - val(b) : val(b) - val(a)))
  }, [data, sort])
  const withOee = (data?.machines ?? []).filter((r) => r.oee !== null)
  const best = withOee.length ? withOee.reduce((a, b) => ((b.oee ?? 0) > (a.oee ?? 0) ? b : a)) : null
  const worst = withOee.length > 1 ? withOee.reduce((a, b) => ((b.oee ?? 1) < (a.oee ?? 1) ? b : a)) : null
  const totalPieces = (data?.machines ?? []).reduce((s, r) => s + r.pieces, 0)

  const chart = (data?.machines ?? []).map((r) => ({
    name: r.name.length > 18 ? `${r.name.slice(0, 17)}…` : r.name,
    Boas: r.good, Refugo: r.bad,
    Disponibilidade: r.availability === null ? null : +(r.availability * 100).toFixed(1),
    Desempenho: r.performance === null ? null : +(Math.min(r.performance, 1.2) * 100).toFixed(1),
    Qualidade: r.quality === null ? null : +(r.quality * 100).toFixed(1),
    OEE: r.oee === null ? null : +(r.oee * 100).toFixed(1),
  }))
  const axis = { stroke: tokens['ink-3'], fontSize: 12 }
  const tip = { contentStyle: { background: tokens.panel, border: `1px solid ${tokens.rule}`, borderRadius: 8 }, labelStyle: { color: tokens.ink } }

  const th = (key: SortKey, label: string) => (
    <th className="num">
      <button className={`th-sort${sort === key ? ' on' : ''}`} onClick={() => setSort(key)} aria-pressed={sort === key}>{label}</button>
    </th>
  )

  return (
    <div className="compare-page">
      <header className="compare-head">
        <div>
          <h2>Comparar máquinas</h2>
          <p className="muted small">{staff ? 'Todas as máquinas' : 'As suas máquinas'} no mesmo período. Os números de cada uma vêm do histórico dela.</p>
        </div>
        {staff && (
          <label className="field inline">
            <span>Cliente</span>
            <select value={clientFilter} onChange={(e) => setClientFilter(e.target.value)}>
              <option value="">Todos</option>
              {clients.map((c) => <option key={c.id} value={String(c.id)}>{c.name}</option>)}
            </select>
          </label>
        )}
        <div className="seg" role="group" aria-label="Período">
          {PERIODS.map((p) => (
            <button key={p.id} className={period === p.id ? 'on' : ''} aria-pressed={period === p.id} onClick={() => setPeriod(p.id)}>{p.label}</button>
          ))}
        </div>
      </header>

      {error && <p className="chen-warn">Não consegui carregar a comparação: {error}</p>}
      {!data && !error && <p className="muted">Carregando…</p>}

      {data && (
        <>
          <section className="compare-cards" aria-label="Destaques">
            <div className="panel compare-card">
              <span className="muted small">Produção total · {data.label.toLowerCase()}</span>
              <strong>{fmt(totalPieces, 0)}</strong>
              <span className="muted small">{data.machines.length} máquinas</span>
            </div>
            {best && (
              <div className="panel compare-card good">
                <span className="muted small"><Trophy size={14} aria-hidden="true" /> Melhor OEE</span>
                <strong>{best.name}</strong>
                <span className="small">OEE {pct(best.oee)} · {fmt(best.pieces, 0)} peças</span>
              </div>
            )}
            {worst && worst.id !== best?.id && (
              <div className="panel compare-card bad">
                <span className="muted small"><ArrowDownRight size={14} aria-hidden="true" /> Menor OEE</span>
                <strong>{worst.name}</strong>
                <span className="small">OEE {pct(worst.oee)} · perde mais em {weakest(worst)}</span>
              </div>
            )}
          </section>

          <section className="compare-charts">
            <div className="panel">
              <h3>Peças boas e refugo</h3>
              <ResponsiveContainer width="100%" height={260}>
                <BarChart data={chart} margin={{ top: 8, right: 8, left: 8, bottom: 8 }}>
                  <CartesianGrid stroke={tokens.grid} vertical={false} />
                  <XAxis dataKey="name" tick={axis} interval={0} />
                  <YAxis tick={axis} tickFormatter={(v: number) => fmt(v, 0)} width={60} />
                  <Tooltip {...tip} formatter={(v) => fmt(Number(v), 0)} />
                  <Legend itemSorter={null} />
                  <Bar dataKey="Boas" stackId="p" fill={tokens['series-1']} />
                  <Bar dataKey="Refugo" stackId="p" fill={tokens.critical} />
                </BarChart>
              </ResponsiveContainer>
            </div>
            <div className="panel">
              <h3>OEE e os três fatores (%)</h3>
              <ResponsiveContainer width="100%" height={260}>
                <BarChart data={chart} margin={{ top: 8, right: 8, left: 0, bottom: 8 }}>
                  <CartesianGrid stroke={tokens.grid} vertical={false} />
                  <XAxis dataKey="name" tick={axis} interval={0} />
                  <YAxis tick={axis} domain={[0, 100]} width={40} />
                  <Tooltip {...tip} formatter={(v) => `${fmt(Number(v), 1)}%`} />
                  <Legend itemSorter={null} />
                  <Bar dataKey="Disponibilidade" fill={tokens['series-1']} />
                  <Bar dataKey="Desempenho" fill={tokens['series-3']} />
                  <Bar dataKey="Qualidade" fill={tokens['series-4']} />
                  <Bar dataKey="OEE" fill="var(--accent)" />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </section>

          <FactoryProduction query={`period=${period}${staff && clientFilter ? `&client_id=${clientFilter}` : ''}`} tokens={tokens} />
          <FactoryStops query={`period=${period}${staff && clientFilter ? `&client_id=${clientFilter}` : ''}`} tokens={tokens} />

          <section className="panel">
            <h3>Máquina a máquina</h3>
            <div className="table-wrap">
              <table className="compare-table">
                <thead>
                  <tr>
                    <th>Máquina</th>
                    {th('oee', 'OEE')}
                    <th className="num">Disp.</th><th className="num">Desemp.</th><th className="num">Qualid.</th>
                    {th('pieces', 'Peças')}
                    {th('scrap_pct', 'Refugo')}
                    {th('pieces_per_hour', 'Peças/h')}
                    {th('unplanned_stop_seconds', 'Parada')}
                    <th>Maior motivo de parada</th>
                    <th className="num">Ciclo (médio / padrão)</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.id} className={r.id === best?.id ? 'best' : r.id === worst?.id ? 'worst' : ''}>
                      <td>
                        <strong>{r.name}</strong>
                        {r.mold && <span className="muted small"> · {r.mold}</span>}
                        {r.warnings.length > 0 && <div className="compare-warn small">{r.warnings[0]}</div>}
                      </td>
                      <td className="num strong">{pct(r.oee)}</td>
                      <td className="num">{pct(r.availability, 0)}</td>
                      <td className="num">{pct(r.performance, 0)}</td>
                      <td className="num">{pct(r.quality, 0)}</td>
                      <td className="num">{fmt(r.pieces, 0)}</td>
                      <td className="num">{r.scrap_pct === null ? '—' : `${fmt(r.scrap_pct, 1)}%`}</td>
                      <td className="num">{r.pieces_per_hour === null ? '—' : fmt(r.pieces_per_hour, 0)}</td>
                      <td className="num">{duration(r.unplanned_stop_seconds)}<span className="muted small"> ({r.stops})</span></td>
                      <td>{r.top_stop ? <>{r.top_stop.reason} <span className="muted small">{duration(r.top_stop.seconds)}</span></> : '—'}</td>
                      <td className="num">
                        {fmt(r.avg_cycle, 1)} / {fmt(r.std_cycle, 1)} s
                        {r.avg_cycle && r.std_cycle && r.avg_cycle > r.std_cycle * 1.05 && <ArrowUpRight size={13} className="compare-slow" aria-label="mais lento que o padrão" />}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {data.without_history.length > 0 && (
              <p className="muted small">Sem histórico ainda: {data.without_history.join(', ')}.</p>
            )}
            <p className="muted small">Parada = paradas não planejadas (intervalo e manutenção preventiva ficam fora). Clique no título de uma coluna para ordenar.</p>
          </section>
        </>
      )}
    </div>
  )
}
