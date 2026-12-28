import { Mail, Send } from 'lucide-react'
import { useEffect, useState, type FormEvent } from 'react'
import { getMyNotifications, listMachines, saveMyNotifications, sendTestEmail, type Machine, type NotifyPrefs } from './api'

const HOURS = Array.from({ length: 24 }, (_, h) => h)
const WEEKDAYS = ['segunda', 'terça', 'quarta', 'quinta', 'sexta', 'sábado', 'domingo']
const EMAIL_OK = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

function errText(e: unknown) {
  return e instanceof Error ? e.message : 'Não deu certo. Tente de novo.'
}

/** Minha conta → Notificações por e-mail: para onde vão e o que a pessoa quer receber. */
export function NotifyPanel() {
  const [email, setEmail] = useState('')
  const [saved, setSaved] = useState('')
  const [prefs, setPrefs] = useState<NotifyPrefs | null>(null)
  const [smtp, setSmtp] = useState(true)
  const [machines, setMachines] = useState<Machine[]>([])
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    getMyNotifications().then((d) => { setEmail(d.email); setSaved(d.email); setPrefs(d.prefs); setSmtp(d.smtp_ready) })
      .catch((e) => setMsg({ ok: false, text: errText(e) }))
    listMachines().then((r) => setMachines(r.machines)).catch(() => {})
  }, [])

  if (!prefs) return <section className="panel"><p className="muted small">Carregando as notificações…</p></section>

  const set = (p: Partial<NotifyPrefs>) => setPrefs({ ...prefs, ...p })
  const chosen = prefs.machines === 'all' ? null : new Set(prefs.machines)
  const toggleMachine = (id: number) => {
    const s = new Set(chosen ?? machines.map((m) => m.id))
    if (s.has(id)) s.delete(id); else s.add(id)
    set({ machines: [...s] })
  }
  const hourSelect = (value: number, onChange: (h: number) => void, label: string) => (
    <select aria-label={label} value={value} onChange={(e) => onChange(Number(e.target.value))}>
      {HOURS.map((h) => <option key={h} value={h}>{String(h).padStart(2, '0')}:00</option>)}
    </select>
  )

  const save = async (ev: FormEvent) => {
    ev.preventDefault()
    setMsg(null)
    if (email && !EMAIL_OK.test(email.trim())) { setMsg({ ok: false, text: 'Confira o e-mail: ele parece incompleto.' }); return }
    setBusy(true)
    try {
      const d = await saveMyNotifications(email.trim(), prefs)
      setEmail(d.email); setSaved(d.email); setPrefs(d.prefs)
      setMsg({ ok: true, text: 'Notificações salvas.' })
    } catch (e) { setMsg({ ok: false, text: errText(e) }) } finally { setBusy(false) }
  }
  const test = async () => {
    setMsg(null); setBusy(true)
    try {
      const r = await sendTestEmail()
      setMsg({ ok: true, text: `E-mail de teste enviado para ${r.to}. Confira a caixa de entrada (e o spam).` })
    } catch (e) { setMsg({ ok: false, text: errText(e) }) } finally { setBusy(false) }
  }

  return (
    <form className="panel inline-form" onSubmit={save} noValidate aria-label="Notificações por e-mail">
      <h3 style={{ margin: 0 }}><Mail size={16} aria-hidden="true" /> Notificações por e-mail</h3>
      {!smtp && <p className="chen-warn">O envio de e-mail ainda não está configurado no servidor. Dá para salvar as preferências; os e-mails só saem depois que o SMTP for configurado.</p>}
      <label className="field">E-mail que recebe
        <input type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="nome@empresa.com.br" />
      </label>

      <fieldset className="field">
        <legend>Na hora</legend>
        <label className="check"><input type="checkbox" checked={prefs.alarms} onChange={(e) => set({ alarms: e.target.checked })} /> Alarme novo numa máquina</label>
        <p className="muted" style={{ margin: 0 }}>Alarmes de até 2 minutos vão no mesmo e-mail. O mesmo alarme não se repete antes de 1 hora.</p>
      </fieldset>

      <fieldset className="field">
        <legend>Relatório por e-mail</legend>
        <div className="notify-row">
          <label className="check"><input type="checkbox" checked={prefs.daily.on} onChange={(e) => set({ daily: { ...prefs.daily, on: e.target.checked } })} /> Todo dia às</label>
          {hourSelect(prefs.daily.hour, (h) => set({ daily: { ...prefs.daily, hour: h } }), 'Hora do relatório diário')}
        </div>
        <div className="notify-row">
          <label className="check"><input type="checkbox" checked={prefs.weekly.on} onChange={(e) => set({ weekly: { ...prefs.weekly, on: e.target.checked } })} /> Toda semana, na</label>
          <select aria-label="Dia do relatório semanal" value={prefs.weekly.weekday} onChange={(e) => set({ weekly: { ...prefs.weekly, weekday: Number(e.target.value) } })}>
            {WEEKDAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}
          </select>
          <span className="muted small">às</span>
          {hourSelect(prefs.weekly.hour, (h) => set({ weekly: { ...prefs.weekly, hour: h } }), 'Hora do relatório semanal')}
        </div>
        <div className="notify-row">
          <label className="check"><input type="checkbox" checked={prefs.monthly.on} onChange={(e) => set({ monthly: { ...prefs.monthly, on: e.target.checked } })} /> Todo dia 1º do mês às</label>
          {hourSelect(prefs.monthly.hour, (h) => set({ monthly: { ...prefs.monthly, hour: h } }), 'Hora do relatório mensal')}
        </div>
      </fieldset>

      <fieldset className="field">
        <legend>Máquinas</legend>
        <div className="notify-row">
          <label className="check"><input type="radio" name="maq" checked={chosen === null} onChange={() => set({ machines: 'all' })} /> Todas as que eu vejo</label>
          <label className="check"><input type="radio" name="maq" checked={chosen !== null} onChange={() => set({ machines: machines.map((m) => m.id) })} /> Só estas:</label>
        </div>
        {chosen !== null && (
          <div className="check-grid">
            {machines.map((m) => (
              <label key={m.id} className="check"><input type="checkbox" checked={chosen.has(m.id)} onChange={() => toggleMachine(m.id)} /> {m.name}</label>
            ))}
          </div>
        )}
      </fieldset>

      <p className="muted small" style={{ margin: 0 }}>Por enquanto só o e-mail de teste é enviado; os alertas e os relatórios entram nas próximas versões, já com estas escolhas.</p>
      {msg && <p className={msg.ok ? 'muted small' : 'chen-warn'} role="status">{msg.text}</p>}
      <div className="form-actions">
        <button type="submit" className="btn primary" disabled={busy}>Salvar</button>
        <button type="button" className="btn" disabled={busy || !saved || email.trim().toLowerCase() !== saved} onClick={test}
          title={!saved ? 'Salve um e-mail primeiro' : undefined}><Send size={14} aria-hidden="true" />Enviar e-mail de teste</button>
      </div>
    </form>
  )
}
