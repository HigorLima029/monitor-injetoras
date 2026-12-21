import { useEffect, useState } from 'react'
import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { getJson } from './api'
import { fmt } from './format'
import { read as readTokens, type Tokens } from './theme'

export interface DashboardData {
  machine: string
  hours: number
  bucket: 'hora' | 'dia'
  kpis: { pieces: number; bad: number; stops: number; stopped_min: number; run_min: number }
  per_bucket: { t: number; label: string; pieces: number }[]
  stops_by_reason: { reason: string; minutes: number; count: number; planned: boolean }[] | null
  oee: { oee: number | null; availability: number | null; performance: number | null; quality: number | null } | null
  warnings: string[]
}

const pct = (v: number | null | undefined) => (v == null ? '—' : `${fmt(v, 1)}%`)
const periodo = (h: number) => (h % 24 === 0 && h > 24 ? `últimos ${h / 24} dias` : `últimas ${h} h`)
const minutos = (m: number) => (m >= 90 ? `${fmt(m / 60, 1)} h` : `${fmt(m, 0)} min`)

/** Dashboard pronto da máquina: números do período, peças por hora (ou dia), paradas por motivo e OEE.
 *  Usado na página Relatórios e dentro da conversa com a Senhora Chen (`compact`). */
export function MachineDashboard({ machineId, hours, tokens, compact = false }: {
  machineId: number; hours: number; tokens?: Tokens; compact?: boolean
}) {
  const [data, setData] = useState<DashboardData | null>(null)
  const [error, setError] = useState('')
  const [tk] = useState<Tokens>(() => tokens ?? readTokens())
  const t = tokens ?? tk

  useEffect(() => {
    let alive = true
    setError('')
    getJson<DashboardData>(`/api/machines/${machineId}/dashboard?hours=${hours}`)
      .then((d) => { if (alive) setData(d) })
      .catch((e: unknown) => { if (alive) setError(e instanceof Error ? e.message : 'erro') })
    return () => { alive = false }
  }, [machineId, hours])

  if (error) return <p className="chen-warn">Não consegui carregar o dashboard: {error}</p>
  if (!data) return <p className="muted small">Carregando o dashboard…</p>

  const k = data.kpis
  const axis = { stroke: t['ink-3'], fontSize: 12 }
  const tip = { contentStyle: { background: t.panel, border: `1px solid ${t.rule}`, borderRadius: 8 }, labelStyle: { color: t.ink } }
  const h = compact ? 170 : 220
  const oeeRows = data.oee && [
    { name: 'Disponibilidade', v: data.oee.availability, c: t['series-1'] },
    { name: 'Desempenho', v: data.oee.performance, c: t['series-3'] },
    { name: 'Qualidade', v: data.oee.quality, c: t['series-4'] },
  ]
  const motivos = (data.stops_by_reason ?? []).slice(0, 6)

  return (
    <div className={`dash${compact ? ' compact' : ''}`}>
      <p className="muted small dash-title"><b>{data.machine}</b> · {periodo(data.hours)}</p>
      <section className="dash-kpis" aria-label="Números do período">
        <div className="panel dash-kpi"><span className="muted small">Peças</span><strong>{fmt(k.pieces, 0)}</strong></div>
        <div className="panel dash-kpi"><span className="muted small">Refugo</span><strong>{fmt(k.bad, 0)}</strong></div>
        <div className="panel dash-kpi"><span className="muted small">Paradas</span><strong>{k.stops}</strong><span className="muted small">{minutos(k.stopped_min)} parado</span></div>
        {data.oee && <div className="panel dash-kpi"><span className="muted small">OEE</span><strong>{pct(data.oee.oee)}</strong></div>}
      </section>

      <section className="dash-charts">
        <div className="panel">
          <h3>Peças por {data.bucket}</h3>
          {data.per_bucket.length === 0 ? <p className="muted small">Sem contagem de peças no período.</p> : (
            <ResponsiveContainer width="100%" height={h}>
              <BarChart data={data.per_bucket} margin={{ top: 4, right: 8, left: -12, bottom: 0 }}>
                <CartesianGrid stroke={t.grid} vertical={false} />
                <XAxis dataKey="label" tick={axis} stroke={t.rule} interval="preserveStartEnd" minTickGap={16} />
                <YAxis tick={axis} stroke={t.rule} allowDecimals={false} />
                <Tooltip {...tip} formatter={(v) => [fmt(Number(v), 0), 'Peças']} />
                <Bar isAnimationActive={false} dataKey="pieces" fill={t['series-1']} radius={[3, 3, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          )}
        </div>

        {data.stops_by_reason && (
          <div className="panel">
            <h3>Paradas por motivo</h3>
            {motivos.length === 0 ? <p className="muted small">Nenhuma parada no período.</p> : (
              <ResponsiveContainer width="100%" height={Math.max(h, motivos.length * 34)}>
                <BarChart data={motivos} layout="vertical" margin={{ top: 4, right: 12, left: 0, bottom: 0 }}>
                  <CartesianGrid stroke={t.grid} horizontal={false} />
                  <XAxis type="number" tick={axis} stroke={t.rule} unit=" min" />
                  <YAxis type="category" dataKey="reason" tick={axis} stroke={t.rule} width={compact ? 96 : 130} />
                  <Tooltip {...tip} formatter={(v) => [`${fmt(Number(v), 1)} min`, 'Tempo parado']} />
                  <Bar isAnimationActive={false} dataKey="minutes" radius={[0, 3, 3, 0]}>
                    {motivos.map((m) => <Cell key={m.reason} fill={m.planned ? t['ink-3'] : t.warning} />)}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            )}
            {motivos.some((m) => m.planned) && <p className="muted small" style={{ margin: '4px 0 0' }}>Em cinza: paradas planejadas.</p>}
          </div>
        )}

        {oeeRows && (
          <div className="panel">
            <h3>OEE: onde a máquina perde</h3>
            <ResponsiveContainer width="100%" height={h}>
              <BarChart data={oeeRows} margin={{ top: 4, right: 8, left: -12, bottom: 0 }}>
                <CartesianGrid stroke={t.grid} vertical={false} />
                <XAxis dataKey="name" tick={axis} stroke={t.rule} />
                <YAxis tick={axis} stroke={t.rule} domain={[0, 100]} unit="%" />
                <Tooltip {...tip} formatter={(v) => [pct(Number(v)), '']} />
                <Bar isAnimationActive={false} dataKey="v" radius={[3, 3, 0, 0]}>
                  {oeeRows.map((r) => <Cell key={r.name} fill={r.c} />)}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
        )}
      </section>
      {data.warnings.length > 0 && <p className="muted small">{data.warnings.join(' ')}</p>}
    </div>
  )
}
