import { AlertTriangle, Boxes, Check, History, Pencil, Plug, Plus, Trash2, Wifi, X } from 'lucide-react'
import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { ApiError, deleteMachine, deletePeripheral, getJson, mountMold, saveMachine, savePeripheral, testMachine, usePoll } from './api'
import type { ClientRow, Machine, MachineInput, MachineKind, MachineList, MachineState, Mold, MoldMount, Peripheral } from './api'
import { dateTime } from './format'
import { isStaff, type Me } from './auth'
import { MachineArt } from './MachineArt'

const KIND_LABEL: Record<MachineKind, string> = {
  chy: 'CHY · CHL3200',
  chy_painel: 'CHY · painel direto (OPC-UA)',
  em63: 'B&R · Euromap 63',
  ads: 'Beckhoff · ADS',
  inovance: 'Inovance · painel Chen Hsong',
  demo: 'Simulada',
}

/** Tipos que falam OPC-UA direto (IP + porta + namespace), com Tela ao vivo por VNC. */
const isOpc = (k: MachineKind) => k === 'chy' || k === 'chy_painel' || k === 'em63' || k === 'inovance'

interface Draft {
  /** id do cliente; '' = em preparação (sem cliente) */
  client_id: string
  name: string
  kind: MachineKind
  host: string
  opcua_port: string
  namespace: string
  ams_net_id: string
  ads_port: string
  vnc_enabled: boolean
  vnc_port: string
  vnc_view_password: string
  vnc_control_password: string
  clear_view: boolean
  clear_control: boolean
  notes: string
}

const EMPTY: Draft = {
  client_id: '', name: '', kind: 'chy', host: '', opcua_port: '4840', namespace: '',
  ams_net_id: '', ads_port: '801', vnc_enabled: false, vnc_port: '5900',
  vnc_view_password: '', vnc_control_password: '', clear_view: false, clear_control: false, notes: '',
}

function draftOf(m: Machine): Draft {
  return {
    client_id: m.client_id == null ? '' : String(m.client_id), name: m.name, kind: m.kind, host: m.host ?? '', opcua_port: String(m.opcua_port ?? 4840),
    namespace: m.namespace == null ? '' : String(m.namespace), ams_net_id: m.ams_net_id ?? '',
    ads_port: String(m.ads_port ?? 801), vnc_enabled: m.vnc_enabled ?? false, vnc_port: String(m.vnc_port ?? 5900),
    vnc_view_password: '', vnc_control_password: '', clear_view: false, clear_control: false, notes: m.notes ?? '',
  }
}

/** Padrão de tela por tipo (o mesmo do servidor: só o Euromap 63 liga a tela sozinho). */
const vncDefault = (k: MachineKind) => k === 'em63'  // ads: desligada, o usuário liga

const isPort = (v: string) => /^\d+$/.test(v) && +v >= 1 && +v <= 65535

/**
 * Na edição, trocar o IP ou a porta VNC faz o servidor apagar as senhas guardadas que não forem
 * digitadas de novo (senão o painel novo receberia a resposta da senha antiga).
 */
function retargets(d: Draft, orig: Draft | null): boolean {
  if (!orig) return false
  const opc = isOpc(d.kind)
  return orig.host.trim() !== d.host.trim() || (opc && (+d.vnc_port || 5900) !== +orig.vnc_port)
}

function validate(d: Draft): Partial<Record<keyof Draft, string>> {
  const e: Partial<Record<keyof Draft, string>> = {}
  if (!d.name.trim()) e.name = 'Dê um nome para a máquina.'
  if (!d.host.trim()) e.host = 'Informe o IP ou o nome da máquina na rede.'
  const opc = isOpc(d.kind)
  if (opc && !isPort(d.opcua_port)) e.opcua_port = 'Use um número de 1 a 65535.'
  if (opc && d.namespace.trim() && !/^\d+$/.test(d.namespace.trim())) e.namespace = 'Use um número inteiro.'
  if (d.kind === 'ads' && !d.ams_net_id.trim()) e.ams_net_id = 'Informe o AMS Net ID (ex.: 192.168.0.10.1.1).'
  if (d.kind === 'ads' && !isPort(d.ads_port)) e.ads_port = 'Use um número de 1 a 65535.'
  if (d.kind === 'ads' && d.vnc_enabled) {
    if (d.vnc_view_password.length > 8) e.vnc_view_password = 'Use até 8 caracteres.'
    if (d.vnc_control_password.length > 8) e.vnc_control_password = 'Use até 8 caracteres.'
  }
  if (opc && d.vnc_enabled && !isPort(d.vnc_port)) e.vnc_port = 'Use um número de 1 a 65535.'
  return e
}

/**
 * Corpo do POST/PUT. Na edição só vão os campos que mudaram (PUT parcial); assim o namespace e a tela
 * que o servidor devolve já resolvidos pelo tipo não viram valores fixos. Namespace em branco = padrão do tipo.
 */
function toInput(d: Draft, orig: Draft | null): MachineInput {
  const kindChanged = !!orig && orig.kind !== d.kind
  const changed = (k: keyof Draft) => !orig || kindChanged || orig[k] !== d[k]
  const body: MachineInput = {}
  const base = (['name', 'kind', 'host', 'notes'] as const)
  for (const k of base) if (!orig || orig[k] !== d[k]) body[k] = d[k].trim() as never
  // vínculo com o cliente; vazio = em preparação (o cliente ainda não vê a máquina)
  if (!orig || orig.client_id !== d.client_id) body.client_id = d.client_id ? +d.client_id : null
  if (d.kind === 'chy' || d.kind === 'chy_painel' || d.kind === 'em63') {
    if (changed('opcua_port')) body.opcua_port = +d.opcua_port
    if (changed('namespace')) body.namespace = d.namespace.trim() ? +d.namespace : null
    if (changed('vnc_enabled')) body.vnc_enabled = d.vnc_enabled
    if (changed('vnc_port')) body.vnc_port = +d.vnc_port || 5900
    // Senha em branco = não enviar: o servidor mantém a que já existe. "Remover" apaga a guardada.
    const target = retargets(d, orig)  // trocando o alvo, o servidor já apaga o que não for digitado
    if (d.clear_view && !target) body.clear_vnc_view_password = true
    else if (d.vnc_view_password) body.vnc_view_password = d.vnc_view_password
    if (d.clear_control && !target) body.clear_vnc_control_password = true
    else if (d.vnc_control_password) body.vnc_control_password = d.vnc_control_password
  } else if (d.kind === 'ads') {
    // Beckhoff: o CERHost roda no servidor (porta interna, sem campo). Só liga/desliga e as senhas desta tela.
    if (changed('vnc_enabled')) body.vnc_enabled = d.vnc_enabled
    const target = retargets(d, orig)
    if (d.clear_view && !target) body.clear_vnc_view_password = true
    else if (d.vnc_view_password) body.vnc_view_password = d.vnc_view_password
    if (d.clear_control && !target) body.clear_vnc_control_password = true
    else if (d.vnc_control_password) body.vnc_control_password = d.vnc_control_password
  } else if (kindChanged) {
    // Simulada não tem Tela ao vivo: volta ao padrão do tipo.
    body.vnc_enabled = null
  }
  if (d.kind === 'ads') {
    if (changed('ams_net_id')) body.ams_net_id = d.ams_net_id.trim()
    if (changed('ads_port')) body.ads_port = +d.ads_port
  }
  return body
}

type Probe = { busy: true } | { busy: false; online: boolean; latency_ms: number | null; at: number }

function Presence({ m, probe }: { m: Machine; probe?: Probe }) {
  let online = m.status?.online ?? null
  let latency = m.status?.latency_ms ?? null
  // O teste manual vale até o servidor registrar uma verificação mais nova.
  if (probe && !probe.busy && probe.at > (m.status?.checked ?? 0)) { online = probe.online; latency = probe.latency_ms }
  const cls = probe?.busy ? 'checking' : online === null ? 'unknown' : online ? 'on' : 'off'
  const text = probe?.busy ? 'Testando…' : online === null ? 'Não verificada'
    : online ? (latency !== null ? `Online · ${Math.round(latency)} ms` : 'Online') : 'Offline'
  return <span className={`presence ${cls}`}><i aria-hidden="true" />{text}</span>
}

const STATE_TEXT: Record<MachineState, string> = {
  produzindo: 'Produzindo', parada: 'Parada', alarme: 'Em alarme', offline: 'Sem conexão',
}
const EM_PREPARACAO = 'Em preparação'

export function MachinesPage({ me }: { me: Me }) {
  const staff = isStaff(me)
  const mae = me.role === 'mae'  // só a conta mãe cadastra, edita e apaga
  // conta mãe e técnico filtram por cliente ("0" = em preparação); o cliente vê só as dele
  const [clientFilter, setClientFilter] = useState('')
  const [onlyAlarm, setOnlyAlarm] = useState(false)
  const url = staff && clientFilter !== '' ? `/api/machines?client_id=${clientFilter}` : '/api/machines'
  const { data, error, reload } = usePoll<MachineList>(url, 10000)
  const clientsList = usePoll<ClientRow[]>(staff ? '/api/clients' : null, 60000).data
  const [editing, setEditing] = useState<Machine | 'new' | null>(null)
  const [probes, setProbes] = useState<Record<number, Probe>>({})
  const [confirmDel, setConfirmDel] = useState<number | null>(null)
  const [notice, setNotice] = useState<string[]>([])

  const shown = useMemo(
    () => (data?.machines ?? []).filter((m) => !onlyAlarm || (m.status?.active_alarms ?? 0) > 0 || m.status?.state === 'alarme'),
    [data, onlyAlarm])
  const groups = useMemo(() => {
    const map = new Map<string, Machine[]>()
    for (const m of shown) {
      const key = m.client_id === null ? EM_PREPARACAO : (m.client_name || 'Cliente')
      map.set(key, [...(map.get(key) ?? []), m])
    }
    // em preparação por último
    return [...map.entries()].sort(([a], [b]) =>
      a === EM_PREPARACAO ? 1 : b === EM_PREPARACAO ? -1 : a.localeCompare(b, 'pt-BR'))
  }, [shown])
  const refresh = () => { reload() }
  const fail = (e: unknown) => setNotice(e instanceof ApiError ? e.messages : [e instanceof Error ? e.message : String(e)])

  const test = async (m: Machine) => {
    setProbes((p) => ({ ...p, [m.id]: { busy: true } }))
    try {
      const r = await testMachine(m.id)
      setProbes((p) => ({ ...p, [m.id]: { busy: false, ...r, at: Date.now() / 1000 } }))
    } catch (e) {
      setProbes((p) => Object.fromEntries(Object.entries(p).filter(([k]) => Number(k) !== m.id)))
      fail(e)
    }
  }
  const remove = async (m: Machine) => {
    setConfirmDel(null); setNotice([])
    try { await deleteMachine(m.id); if (editing !== 'new' && editing?.id === m.id) setEditing(null); refresh() } catch (e) { fail(e) }
  }

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h2>Máquinas</h2>
          <p>{staff
            ? 'Máquinas de todos os clientes e as em preparação. O Monitor só lê os dados; nada é enviado à máquina.'
            : `Máquinas de ${me.client_name || 'sua empresa'}. O Monitor só lê os dados; nada é enviado à máquina.`}</p>
        </div>
        <span className="spacer" />
        {mae && (
          <button className="btn primary" onClick={() => { setEditing('new'); setNotice([]) }}><Plus size={16} aria-hidden="true" />Nova máquina</button>
        )}
      </div>

      {staff && (
        <div className="filters" role="search" aria-label="Filtrar máquinas">
          <label className="field">
            <span>Cliente</span>
            <select value={clientFilter} onChange={(e) => setClientFilter(e.target.value)}>
              <option value="">Todos</option>
              {(clientsList ?? []).map((c) => <option key={c.id} value={String(c.id)}>{c.name}{c.active ? '' : ' (desativado)'}</option>)}
              <option value="0">{EM_PREPARACAO}</option>
            </select>
          </label>
          <label className="check"><input type="checkbox" checked={onlyAlarm} onChange={(e) => setOnlyAlarm(e.target.checked)} />Só com alarme</label>
        </div>
      )}

      {error && !data && <div className="banner error" role="alert"><AlertTriangle size={18} aria-hidden="true" /><p>Não consegui carregar a lista de máquinas. {error}</p></div>}
      {notice.length > 0 && (
        <div className="banner error" role="alert">
          <AlertTriangle size={18} aria-hidden="true" />
          <div>{notice.map((n) => <p key={n}>{n}</p>)}</div>
        </div>
      )}

      <div className={`machines-layout${editing ? ' with-form' : ''}`}>
        <div className="stack">
          {data && data.machines.length === 0 && (
            <div className="panel"><p className="muted" style={{ margin: 0 }}>
              {!staff ? 'Nenhuma máquina liberada para você ainda. Fale com a Chen Hsong.'
                : clientFilter !== '' ? 'Nenhuma máquina neste filtro.'
                : mae ? <>Nenhuma máquina cadastrada ainda. Use <b>Nova máquina</b> para começar; o tipo <b>Simulada</b> serve para experimentar.</>
                : 'Nenhuma máquina cadastrada ainda.'}
            </p></div>
          )}
          {data && data.machines.length > 0 && shown.length === 0 && (
            <div className="panel"><p className="muted" style={{ margin: 0 }}>Nenhuma máquina em alarme agora.</p></div>
          )}
          {!data && !error && <p className="muted">Carregando…</p>}
          {groups.map(([client, list]) => (
            <section key={client} className="panel" aria-label={client === EM_PREPARACAO ? EM_PREPARACAO : `Cliente ${client}`}>
              <div className="panel-head"><h3>{client}</h3><span className="note">{list.length === 1 ? '1 máquina' : `${list.length} máquinas`}</span></div>
              <ul className="machine-list">
                {list.map((m) => {
                  const st = m.status?.state ?? null
                  const alarms = m.status?.active_alarms ?? 0
                  return (
                    <li key={m.id} className="machine-row">
                      <MachineArt m={m} onChanged={reload} canEdit={mae} />
                      <div className="machine-main">
                        <div className="machine-title">
                          <strong>{m.name}</strong>
                          {st && <span className={`state-text ${st}`}>{STATE_TEXT[st]}</span>}
                          {alarms > 0 && <span className="alarm-chip">{alarms === 1 ? '1 alarme' : `${alarms} alarmes`}</span>}
                          {m.vnc_sem_senha && (
                            <span className="warn-chip" title="A tela ao vivo deste painel não tem senha VNC. Coloque a senha na visita de instalação.">
                              <AlertTriangle size={12} aria-hidden="true" />Painel sem senha VNC
                            </span>
                          )}
                        </div>
                        <div className="machine-sub">
                          <span>{KIND_LABEL[m.kind]}</span>
                          {m.host && <span className="num">{m.host}</span>}
                          <Presence m={m} probe={probes[m.id]} />
                        </div>
                        <MoldControl m={m} staff={staff} onChanged={reload} onError={fail} />
                        {mae && <PeripheralControl m={m} onError={fail} />}
                      </div>
                      <div className="machine-actions">
                        <a className="btn primary" href={`#/m/${m.id}/geral`}>Abrir</a>
                        {mae && <button className="btn" onClick={() => { setEditing(m); setNotice([]) }}><Pencil size={14} aria-hidden="true" />Editar</button>}
                        {staff && <button className="btn" disabled={probes[m.id]?.busy} onClick={() => test(m)}><Wifi size={14} aria-hidden="true" />Testar conexão</button>}
                        {mae && <>
                          {confirmDel === m.id ? (
                            <span className="confirm">
                              <button className="btn danger" onClick={() => remove(m)}>Apagar “{m.name}”</button>
                              <button className="btn" onClick={() => setConfirmDel(null)}>Cancelar</button>
                            </span>
                          ) : (
                            <button className="btn" onClick={() => setConfirmDel(m.id)}><Trash2 size={14} aria-hidden="true" />Apagar</button>
                          )}
                        </>}
                      </div>
                    </li>
                  )
                })}
              </ul>
            </section>
          ))}
        </div>

        {editing && mae && (
          <MachineForm
            key={editing === 'new' ? 'new' : editing.id}
            machine={editing === 'new' ? null : editing}
            clients={clientsList ?? []}
            onClose={() => setEditing(null)}
            onSaved={() => { setEditing(null); refresh() }}
          />
        )}
      </div>
    </div>
  )
}

function MachineForm({ machine, clients, onClose, onSaved }: {
  machine: Machine | null; clients: ClientRow[]; onClose: () => void; onSaved: () => void
}) {
  const orig = useMemo(() => (machine ? draftOf(machine) : null), [machine])
  const [d, setD] = useState<Draft>(orig ?? { ...EMPTY, vnc_enabled: vncDefault(EMPTY.kind) })
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    const h = heading.current
    if (!h) return
    h.focus({ preventScroll: true })
    if (window.matchMedia('(max-width: 820px)').matches) h.scrollIntoView({ block: 'start' })
  }, [])
  const [touched, setTouched] = useState<Partial<Record<keyof Draft, boolean>>>({})
  const [submitted, setSubmitted] = useState(false)
  const [serverErrors, setServerErrors] = useState<string[]>([])
  const [saving, setSaving] = useState(false)
  const errors = validate(d)
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setD((x) => ({ ...x, [k]: v }))
  const err = (k: keyof Draft) => (submitted || touched[k] ? errors[k] : undefined)
  const blur = (k: keyof Draft) => () => setTouched((t) => ({ ...t, [k]: true }))
  const opc = isOpc(d.kind)
  const hadPassword = !!machine && (machine.has_view_password || machine.has_control_password)
  const retarget = retargets(d, orig) && hadPassword
  const keepHint = (has: boolean | undefined) => (has && !retarget ? 'deixe em branco para manter' : '')

  const submit = async (ev: FormEvent) => {
    ev.preventDefault()
    setSubmitted(true)
    if (Object.keys(errors).length) return
    setSaving(true); setServerErrors([])
    try {
      await saveMachine(toInput(d, orig), machine?.id)
      onSaved()
    } catch (e) {
      setServerErrors(e instanceof ApiError ? e.messages : [e instanceof Error ? e.message : String(e)])
    } finally {
      setSaving(false)
    }
  }

  const text = (k: keyof Draft, label: string, extra: { hint?: string; placeholder?: string; list?: string; inputMode?: 'numeric'; type?: string; disabled?: boolean; maxLength?: number } = {}) => (
    <label className="field">
      {label}
      <input
        type={extra.type ?? 'text'} inputMode={extra.inputMode} list={extra.list} disabled={extra.disabled} maxLength={extra.maxLength}
        value={d[k] as string} placeholder={extra.placeholder}
        autoComplete={extra.type === 'password' ? 'new-password' : 'off'}
        aria-invalid={err(k) ? true : undefined}
        onChange={(e) => set(k, e.target.value as never)} onBlur={blur(k)}
      />
      {err(k) ? <span className="field-error">{err(k)}</span> : extra.hint && <span className="field-hint">{extra.hint}</span>}
    </label>
  )

  return (
    <form className="panel machine-form" onSubmit={submit} noValidate aria-label={machine ? `Editar ${machine.name}` : 'Nova máquina'}>
      <div className="panel-head">
        <h3 ref={heading} tabIndex={-1}>{machine ? `Editar ${machine.name}` : 'Nova máquina'}</h3>
        <button type="button" className="btn icon right" onClick={onClose} aria-label="Fechar formulário" title="Fechar"><X size={16} aria-hidden="true" /></button>
      </div>

      {serverErrors.length > 0 && (
        <div className="banner error" role="alert"><AlertTriangle size={18} aria-hidden="true" /><div>{serverErrors.map((s) => <p key={s}>{s}</p>)}</div></div>
      )}

      <div className="form-grid">
        <label className="field">
          Cliente
          <select value={d.client_id} onChange={(e) => set('client_id', e.target.value)}>
            <option value="">{EM_PREPARACAO} (o cliente ainda não vê)</option>
            {clients.filter((c) => c.active || String(c.id) === d.client_id).map((c) => (
              <option key={c.id} value={String(c.id)}>{c.name}{c.active ? '' : ' (desativado)'}</option>
            ))}
          </select>
          <span className="field-hint">Cadastre e teste a máquina em preparação; vincule ao cliente quando estiver pronta.</span>
        </label>
        {text('name', 'Nome da máquina', { placeholder: 'Ex.: Injetora 03' })}
        <label className="field">
          Tipo
          <select value={d.kind} onChange={(e) => { const k = e.target.value as MachineKind; setD((x) => ({ ...x, kind: k, namespace: '', vnc_enabled: vncDefault(k) })) }}>
            {(Object.keys(KIND_LABEL) as MachineKind[]).map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
          </select>
        </label>
        {text('host', d.kind === 'demo' ? 'IP ou nome (qualquer valor)' : 'IP ou nome na rede', { placeholder: '192.168.0.50' })}

        {opc && (
          <>
            {text('opcua_port', 'Porta OPC-UA', { inputMode: 'numeric' })}
            {text('namespace', 'Namespace OPC-UA', { inputMode: 'numeric', placeholder: 'padrão do tipo', hint: 'Deixe em branco para usar o padrão do tipo.' })}
          </>
        )}
        {d.kind === 'ads' && (
          <>
            {text('ams_net_id', 'AMS Net ID', { placeholder: '192.168.0.10.1.1' })}
            {text('ads_port', 'Porta ADS', { inputMode: 'numeric' })}
          </>
        )}
      </div>

      {(opc || d.kind === 'ads') && (
        <fieldset className="form-group">
          <legend>{opc ? 'Tela ao vivo (VNC)' : 'Tela ao vivo (CERHost)'}</legend>
          <label className="check"><input type="checkbox" checked={d.vnc_enabled} onChange={(e) => set('vnc_enabled', e.target.checked)} />{opc ? 'Mostrar a tela da máquina no monitor' : 'Mostrar a tela da Beckhoff (CERHost) no monitor'}</label>
          {retarget && (
            <p className="retarget-hint" role="status"><AlertTriangle size={14} aria-hidden="true" /> Ao trocar o IP ou a porta, digite as senhas de novo.</p>
          )}
          {d.vnc_enabled && (
            <div className="form-grid">
              {opc && text('vnc_port', 'Porta VNC', { inputMode: 'numeric' })}
              <div className="stack-tight">
                {text('vnc_view_password', 'Senha de visualização', {
                  type: 'password', maxLength: d.kind === 'ads' ? 8 : undefined, placeholder: keepHint(machine?.has_view_password),
                  hint: opc ? 'Só assistir a tela.' : 'Só assistir a tela. Senhas desta tela no Monitor, até 8 caracteres.', disabled: d.clear_view && !retarget,
                })}
                {machine?.has_view_password && !retarget && (
                  <label className="check"><input type="checkbox" checked={d.clear_view}
                    onChange={(e) => setD((x) => ({ ...x, clear_view: e.target.checked, vnc_view_password: '' }))} />Remover senha de visualização</label>
                )}
              </div>
              <div className="stack-tight">
                {text('vnc_control_password', 'Senha de operação', {
                  type: 'password', maxLength: d.kind === 'ads' ? 8 : undefined, placeholder: keepHint(machine?.has_control_password),
                  hint: opc ? 'Opcional. Quem a digitar pode assumir o controle da tela.' : 'Opcional. Quem a digitar pode assumir o controle da tela. Até 8 caracteres.', disabled: d.clear_control && !retarget,
                })}
                {machine?.has_control_password && !retarget && (
                  <label className="check"><input type="checkbox" checked={d.clear_control}
                    onChange={(e) => setD((x) => ({ ...x, clear_control: e.target.checked, vnc_control_password: '' }))} />Remover senha de operação</label>
                )}
              </div>
            </div>
          )}
        </fieldset>
      )}

      <label className="field">
        Observações
        <textarea rows={2} value={d.notes} onChange={(e) => set('notes', e.target.value)} />
      </label>

      <div className="form-actions">
        <button type="submit" className="btn primary" disabled={saving}><Check size={16} aria-hidden="true" />{saving ? 'Salvando…' : machine ? 'Salvar alterações' : 'Cadastrar máquina'}</button>
        <button type="button" className="btn" onClick={onClose}>Cancelar</button>
      </div>
    </form>
  )
}

/** Molde montado na máquina: equipe e o cliente da máquina trocam. Só aparecem moldes do mesmo cliente. */
function MoldControl({ m, staff, onChanged, onError }: { m: Machine; staff: boolean; onChanged: () => void; onError: (e: unknown) => void }) {
  const [picking, setPicking] = useState(false)
  const [molds, setMolds] = useState<Mold[] | null>(null)
  const [choice, setChoice] = useState('')
  const [busy, setBusy] = useState(false)
  const [history, setHistory] = useState<MoldMount[] | null>(null)
  const cur = m.mold ?? null

  const startPick = async () => {
    setPicking(true); setChoice(cur?.mold_id != null ? String(cur.mold_id) : '')
    try { setMolds((await getJson<{ molds: Mold[] }>(staff ? `/api/molds?client_id=${m.client_id ?? 0}` : '/api/molds')).molds) } catch (e) { onError(e); setPicking(false) }
  }
  const confirm = async () => {
    setBusy(true)
    try {
      const r = await mountMold(m.id, choice === '' ? null : Number(choice))
      setPicking(false); if (history) setHistory(r.history); onChanged()
    } catch (e) { onError(e) } finally { setBusy(false) }
  }
  const toggleHistory = async () => {
    if (history) { setHistory(null); return }
    try { setHistory((await getJson<{ history: MoldMount[] }>(`/api/machines/${m.id}/mold`)).history) } catch (e) { onError(e) }
  }
  const free = (x: Mold) => !x.mounted_on || x.mounted_on.machine_id === m.id

  return (
    <div className="mold-line">
      <span className="machine-sub">
        <Boxes size={14} aria-hidden="true" />
        {cur
          ? <span>Molde <b className="num">{cur.mold_code}</b>{cur.mold_name && ` · ${cur.mold_name}`} · <b className="num">{cur.active_cavities}</b> {cur.active_cavities === 1 ? 'peça' : 'peças'} por ciclo</span>
          : <span className="muted">Sem molde: conta 1 peça por ciclo</span>}
        {!picking && <button className="btn link" onClick={startPick}>Trocar molde</button>}
        <button className="btn link" onClick={toggleHistory} aria-expanded={!!history}><History size={13} aria-hidden="true" />Histórico</button>
      </span>
      {picking && (
        <span className="form-actions">
          <label className="field inline">
            <span className="sr-label">Molde para {m.name}</span>
            <select value={choice} onChange={(e) => setChoice(e.target.value)} disabled={!molds}>
              <option value="">Sem molde (1 peça por ciclo)</option>
              {molds?.filter(free).map((x) => <option key={x.id} value={x.id}>{x.code}{x.name && ` · ${x.name}`} · {x.active_cavities} cav.</option>)}
            </select>
          </label>
          <button className="btn primary" disabled={busy || !molds || choice === (cur?.mold_id != null ? String(cur.mold_id) : '')} onClick={confirm}>
            {busy ? 'Trocando…' : 'Confirmar troca'}
          </button>
          <button className="btn" onClick={() => setPicking(false)}>Cancelar</button>
          {molds && molds.length === 0 && <span className="field-hint">Cadastre um molde deste cliente em Moldes.</span>}
        </span>
      )}
      {history && (
        history.length === 0
          ? <p className="muted small">Nenhuma troca de molde registrada.</p>
          : <ul className="mold-history">
              {history.map((h) => (
                <li key={h.id}>
                  <b className="num">{h.mold_code}</b>{h.mold_name && ` · ${h.mold_name}`} · {h.active_cavities} cav.
                  <span className="muted"> — {dateTime(h.mounted_at)} até {h.removed_at ? dateTime(h.removed_at) : 'agora'}</span>
                </li>
              ))}
            </ul>
      )}
    </div>
  )
}

interface PeriDraft { name: string; host: string; port: string; enabled: boolean }

/** Cadastro dos periféricos da máquina (tem IP e porta): só a conta mãe. */
function PeripheralControl({ m, onError }: { m: Machine; onError: (e: unknown) => void }) {
  const { data, reload } = usePoll<{ peripherals: Peripheral[] }>(`/api/machines/${m.id}/peripherals`, 60000)
  const list = data?.peripherals ?? []
  const onChanged = reload
  const [editing, setEditing] = useState<Peripheral | 'new' | null>(null)
  const [draft, setDraft] = useState<PeriDraft>({ name: 'Shini', host: '', port: '4841', enabled: true })
  const [busy, setBusy] = useState(false)
  const [confirmDel, setConfirmDel] = useState<number | null>(null)

  const start = (p: Peripheral | 'new') => {
    setEditing(p); setConfirmDel(null)
    setDraft(p === 'new'
      ? { name: 'Shini', host: m.host ?? '', port: '4841', enabled: true }
      : { name: p.name, host: p.host ?? '', port: String(p.port ?? 4841), enabled: p.enabled })
  }
  const portOk = /^\d+$/.test(draft.port) && +draft.port >= 1 && +draft.port <= 65535
  const valid = draft.name.trim() !== '' && draft.host.trim() !== '' && portOk
  const save = async (e: FormEvent) => {
    e.preventDefault()
    if (!valid || editing === null) return
    setBusy(true)
    try {
      const body = { name: draft.name.trim(), host: draft.host.trim(), port: +draft.port, enabled: draft.enabled }
      await savePeripheral(m.id, body, editing === 'new' ? undefined : editing.id)
      setEditing(null); onChanged()
    } catch (err) { onError(err) } finally { setBusy(false) }
  }
  const remove = async (p: Peripheral) => {
    setConfirmDel(null)
    try { await deletePeripheral(p.id); onChanged() } catch (err) { onError(err) }
  }

  return (
    <div className="mold-line">
      {list.map((p) => (
        <span key={p.id} className="machine-sub">
          <Plug size={14} aria-hidden="true" />
          <span><b>{p.name}</b> · {p.kind_label} · <span className="num">{p.host ?? ''}:{p.port ?? ''}</span>{!p.enabled && <span className="muted"> · leitura desligada</span>}</span>
          <button className="btn link" onClick={() => start(p)}>Editar</button>
          {confirmDel === p.id ? (
            <>
              <button className="btn link danger-text" onClick={() => remove(p)}>Remover “{p.name}”</button>
              <button className="btn link" onClick={() => setConfirmDel(null)}>Cancelar</button>
            </>
          ) : (
            <button className="btn link" onClick={() => setConfirmDel(p.id)}>Remover</button>
          )}
        </span>
      ))}
      {list.length === 0 && editing === null && (
        <span className="machine-sub">
          <Plug size={14} aria-hidden="true" />
          <span className="muted">Sem periférico</span>
          <button className="btn link" onClick={() => start('new')}>Adicionar periférico</button>
        </span>
      )}
      {list.length > 0 && editing === null && (
        <span className="machine-sub"><button className="btn link" onClick={() => start('new')}>Adicionar outro periférico</button></span>
      )}
      {editing !== null && (
        <form className="form-actions" onSubmit={save} noValidate aria-label={editing === 'new' ? `Novo periférico de ${m.name}` : `Editar ${editing.name}`}>
          <label className="field inline">
            <span>Nome</span>
            <input value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} placeholder="Shini" />
          </label>
          <label className="field inline">
            <span>IP do gateway</span>
            <input className="num" value={draft.host} onChange={(e) => setDraft({ ...draft, host: e.target.value })} placeholder="10.210.0.71" />
          </label>
          <label className="field inline">
            <span>Porta</span>
            <input className="num" inputMode="numeric" value={draft.port} onChange={(e) => setDraft({ ...draft, port: e.target.value })} style={{ width: 80 }} />
          </label>
          <label className="check">
            <input type="checkbox" checked={draft.enabled} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} />
            Ler agora
          </label>
          <button className="btn primary" type="submit" disabled={busy || !valid}>{busy ? 'Salvando…' : editing === 'new' ? 'Adicionar Shini' : 'Salvar periférico'}</button>
          <button className="btn" type="button" onClick={() => setEditing(null)}>Cancelar</button>
          {!portOk && <span className="field-hint">Porta entre 1 e 65535 (o Shini usa 4841).</span>}
        </form>
      )}
    </div>
  )
}
