import { AlertTriangle, Gauge, Settings2, X } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import type { Oee, OeeSettings } from './api'
import { ApiError, saveOeeSettings, usePoll } from './api'
import { duration } from './format'

const pct = (x: number | null) => (x == null ? '—' : `${(x * 100).toLocaleString('pt-BR', { maximumFractionDigits: 1 })}%`)
const tone = (x: number | null) => (x == null ? 'none' : x >= 0.85 ? 'good' : x >= 0.6 ? 'mid' : 'low')

function Bar({ label, value, hint }: { label: string; value: number | null; hint: string }) {
  return (
    <div className="oee-bar">
      <div className="oee-bar-head"><span>{label}</span><b className="num">{pct(value)}</b></div>
      <div className={`pbar ${tone(value)}`}><span style={{ width: `${Math.min(100, (value ?? 0) * 100)}%` }} /></div>
      <span className="muted small">{hint}</span>
    </div>
  )
}

/** OEE do turno (ou do dia) com as três partes, para ver onde está a perda. */
export function OeeCard({ api }: { api: (path: string) => string }) {
  const o = usePoll<Oee>(api('/oee?period=atual'), 30000).data
  if (!o) return null
  return (
    <section className="panel oee-card" aria-label="OEE">
      <div className="panel-head">
        <h3><Gauge size={16} aria-hidden="true" /> OEE · {o.label}</h3>
        <span className="spacer" />
        <span className={`oee-big ${tone(o.oee)}`}>{pct(o.oee)}</span>
      </div>
      <div className="oee-bars">
        <Bar label="Disponibilidade" value={o.availability}
          hint={`Produzindo ${duration(o.run_seconds)} de ${duration(o.planned_seconds)} planejados · parado ${duration(o.unplanned_stop_seconds)}`} />
        <Bar label="Desempenho" value={o.performance}
          hint={o.performance == null ? 'Sem ciclo padrão no molde' : `${o.cycles.toLocaleString('pt-BR')} ciclos · ideal ${duration(o.ideal_seconds)}`} />
        <Bar label="Qualidade" value={o.quality}
          hint={`${o.pieces.toLocaleString('pt-BR')} peças · ${o.bad.toLocaleString('pt-BR')} refugo`} />
      </div>
      {o.warnings.length > 0 && (
        <ul className="oee-warn">{o.warnings.map((w) => <li key={w}><AlertTriangle size={13} aria-hidden="true" /> {w}</li>)}</ul>
      )}
    </section>
  )
}

/** OEE por dia (ou por turno) para a página de Produção. */
export function OeeTable({ api, machineId }: { api: (path: string) => string; machineId: number }) {
  const { data: d, reload } = usePoll<{ rows: Oee[]; shifts: string }>(api('/oee/daily?days=7'), 120000)
  const settings = usePoll<OeeSettings>(api('/oee-settings'), 120000)
  const [editing, setEditing] = useState(false)
  if (!d) return null
  return (
    <section className="panel" aria-label="OEE por dia">
      <div className="panel-head">
        <h3>OEE {d.shifts ? 'por turno' : 'por dia'} · últimos 7 dias</h3>
        <span className="spacer" />
        {!editing && settings.data && (
          <button className="btn" onClick={() => setEditing(true)}><Settings2 size={14} aria-hidden="true" />Turnos e parada mínima</button>
        )}
      </div>
      {editing && settings.data && (
        <OeeSettingsForm machineId={machineId} current={settings.data} onClose={() => setEditing(false)}
          onSaved={() => { setEditing(false); settings.reload(); reload() }} />
      )}
      {d.rows.length === 0 ? <p className="muted" style={{ margin: 0 }}>Sem leituras desta máquina nos últimos 7 dias.</p> : (
        <div className="table-wrap">
          <table>
            <thead><tr><th scope="col">Dia</th><th scope="col">{d.shifts ? 'Turno' : 'Período'}</th><th scope="col" className="num">OEE</th>
              <th scope="col" className="num">Disponib.</th><th scope="col" className="num">Desemp.</th><th scope="col" className="num">Qualidade</th>
              <th scope="col" className="num">Lido</th><th scope="col" className="num">Parado</th><th scope="col" className="num">Peças</th></tr></thead>
            <tbody>
              {d.rows.map((r) => (
                <tr key={r.start}>
                  <td className="num">{r.day}</td><td>{r.label}</td>
                  <td className="num"><b className={`oee-num ${tone(r.oee)}`}>{pct(r.oee)}</b></td>
                  <td className="num">{pct(r.availability)}</td><td className="num">{pct(r.performance)}</td><td className="num">{pct(r.quality)}</td>
                  <td className="num">{duration(r.monitored_seconds)}</td><td className="num">{duration(r.unplanned_stop_seconds)}</td>
                  <td className="num">{r.pieces.toLocaleString('pt-BR')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="muted small" style={{ margin: '8px 0 0' }}>"Lido" é o tempo em que o Monitor estava lendo a máquina: o resto fica fora do cálculo.</p>
    </section>
  )
}

const minutesText = (sec: number) => String(+(sec / 60).toFixed(1)).replace('.', ',')

function validateSettings(shifts: string, stopMin: string): { shifts?: string; stopMin?: string } {
  const e: { shifts?: string; stopMin?: string } = {}
  const bad = shifts.split(/[,;]/).map((x) => x.trim()).filter(Boolean).find((x) => !/^\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2}$/.test(x))
  if (bad) e.shifts = `O turno "${bad}" não está no formato HH:MM-HH:MM.`
  const min = Number(stopMin.replace(',', '.'))
  if (!(min >= 0.5 && min <= 1440)) e.stopMin = 'Use de 0,5 a 1440 minutos.'
  return e
}

/** Turnos e tempo mínimo de parada desta máquina. Vale a partir de agora; fica nos registros. */
function OeeSettingsForm({ machineId, current, onClose, onSaved }: {
  machineId: number; current: OeeSettings; onClose: () => void; onSaved: () => void
}) {
  const [shifts, setShifts] = useState(current.shifts)
  const [stopMin, setStopMin] = useState(minutesText(current.stop_min_seconds))
  const [touched, setTouched] = useState({ shifts: false, stopMin: false })
  const [busy, setBusy] = useState(false)
  const [errs, setErrs] = useState<string[]>([])
  const v = validateSettings(shifts, stopMin)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (v.shifts || v.stopMin) { setTouched({ shifts: true, stopMin: true }); return }
    setBusy(true); setErrs([])
    try {
      await saveOeeSettings(machineId, { shifts: shifts.trim(), stop_min_seconds: Math.round(Number(stopMin.replace(',', '.')) * 60) })
      onSaved()
    } catch (err) { setErrs(err instanceof ApiError ? err.messages : [String(err)]) } finally { setBusy(false) }
  }

  return (
    <form className="oee-settings form-grid" onSubmit={submit} aria-label="Turnos e parada mínima">
      <div className="panel-head"><h3>Turnos e parada mínima</h3><span className="spacer" />
        <button type="button" className="btn icon" onClick={onClose} aria-label="Fechar"><X size={16} /></button></div>
      <label className="field">
        Turnos
        <input value={shifts} onChange={(e) => setShifts(e.target.value)} onBlur={() => setTouched({ ...touched, shifts: true })}
          placeholder="06:00-14:00, 14:00-22:00, 22:00-06:00" aria-invalid={touched.shifts && v.shifts ? true : undefined} />
        {touched.shifts && v.shifts ? <span className="field-error">{v.shifts}</span>
          : <span className="field-hint">Separados por vírgula. Em branco = o OEE é calculado pelo dia inteiro.</span>}
      </label>
      <label className="field">
        Parada mínima (minutos)
        <input inputMode="decimal" value={stopMin} onChange={(e) => setStopMin(e.target.value)}
          onBlur={() => setTouched({ ...touched, stopMin: true })} aria-invalid={touched.stopMin && v.stopMin ? true : undefined} />
        {touched.stopMin && v.stopMin ? <span className="field-error">{v.stopMin}</span>
          : <span className="field-hint">Sem ciclo por menos que isso é micro-parada: não vira parada nem pede motivo.</span>}
      </label>
      <p className="field-hint">Vale a partir de agora para esta máquina; as paradas já registradas não mudam.</p>
      {errs.length > 0 && <div className="banner error" role="alert"><AlertTriangle size={16} aria-hidden="true" /><div>{errs.map((x) => <p key={x}>{x}</p>)}</div></div>}
      <div className="form-actions">
        <button className="btn primary" type="submit" disabled={busy}>{busy ? 'Salvando…' : 'Salvar turnos e parada mínima'}</button>
        <button className="btn" type="button" onClick={onClose}>Cancelar</button>
      </div>
    </form>
  )
}
