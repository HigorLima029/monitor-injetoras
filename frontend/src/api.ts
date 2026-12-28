import { useCallback, useEffect, useRef, useState } from 'react'
import type { Brand } from './brand'

export type MachineState = 'produzindo' | 'parada' | 'alarme' | 'offline'

export interface Status {
  connected: boolean
  state: MachineState
  last_ok: number | null
  last_error: string | null
  tag_count: number
  reads: number
  active_alarms: string[]
  server_time: number
}

export interface Live {
  status: Status
  values: Record<string, number | string | null>
}

export interface Zone {
  label: string
  actual: string
  setpoint: string
  min: string
  max: string
}

export type MachineKind = 'chy' | 'chy_painel' | 'em63' | 'ads' | 'inovance' | 'demo'

export interface MachineStatus {
  online: boolean | null
  latency_ms: number | null
  checked: number | null
  state?: MachineState | null
  active_alarms?: number
}

/**
 * Máquina como o usuário pode vê-la. O cliente (ou "ver como o cliente") recebe só id, nome,
 * tipo, cliente, status e se há tela: os dados de conexão vêm só para conta mãe e técnico.
 */
export interface Machine {
  id: number
  client_id: number | null
  client_name: string
  name: string
  kind: MachineKind
  profile: 'chy' | 'chy_painel' | 'em63' | 'ads' | 'inovance'
  status?: MachineStatus
  vnc?: boolean
  /** versão (mtime) da imagem da máquina; null = sem imagem */
  image_v?: number | null
  host?: string
  opcua_port?: number
  namespace?: number | null
  ams_net_id?: string
  ads_port?: number
  vnc_enabled?: boolean
  vnc_port?: number
  notes?: string
  stop_min_seconds?: number
  shifts?: string
  has_view_password?: boolean
  has_control_password?: boolean
  vnc_sem_senha?: boolean
  opcua_url?: string
  mold?: MoldMount | null
  peripherals?: Peripheral[]
}

export interface ClientRow {
  id: number
  name: string
  active: boolean
  machines: number
  modules: string[]
  brand: Brand
}

export interface ModuleDef { key: string; label: string }

/** Periférico ligado a uma máquina (ex.: alimentador Shini), lido por OPC-UA. Só leitura. */
export interface Peripheral {
  id: number
  machine_id: number
  kind: string
  kind_label: string
  name: string
  /** Só para a equipe (cliente não recebe dados de conexão). */
  host?: string
  port?: number
  enabled: boolean
  notes?: string
  url?: string
}

export type PeripheralState = 'succao' | 'standby' | 'alarme' | 'offline' | 'desligado' | 'desativado' | 'outro'

export interface PeripheralLive extends Peripheral {
  connected: boolean
  online: boolean
  state: PeripheralState
  estado: string | null
  last_ok: number | null
  last_error: string | null
  active_events: string[]
  acao: Record<string, boolean>
  io: Record<string, boolean>
  params: { key: string; label: string; unit: string; value: number | null }[]
  counters: { leituras_ok?: number | null; erros?: number | null; segundos_desde_ultima_leitura?: number | null }
}

export interface PeripheralEvent {
  peripheral_id: number
  peripheral_name: string
  kind: string
  label: string
  started: number
  ended: number | null
}

export type PeripheralInput = { name: string; host: string; port: number; kind?: string; enabled?: boolean; notes?: string }

/** Molde cadastrado. Peças = ciclos da máquina x cavidades ativas do molde montado. */
export interface Mold {
  id: number
  code: string
  name: string
  cavities: number
  active_cavities: number
  notes: string
  std_cycle: number | null
  client_id: number | null
  client_name?: string | null
  mounted_on?: { machine_id: number; machine_name: string } | null
}

/** Uma montagem de molde numa máquina (foto do molde no momento em que foi montado). */
export interface MoldMount {
  id: number
  machine_id: number
  mold_id: number | null
  mold_code: string
  mold_name: string
  active_cavities: number
  mounted_at: number
  removed_at: number | null
}

export type MoldInput = { code: string; name: string; cavities: number; active_cavities?: number | null; notes: string; std_cycle: number | null; client_id?: number | null }

/**
 * Campos enviados ao cadastrar/editar; senha em branco = não enviar (o servidor mantém a atual).
 * clear_* apaga a senha guardada. vnc_enabled null = padrão do tipo.
 */
export type MachineInput = Partial<Omit<Machine, 'id' | 'status' | 'has_view_password' | 'has_control_password' | 'profile' | 'opcua_url' | 'vnc_enabled' | 'client_name' | 'vnc' | 'vnc_sem_senha'>> & {
  vnc_enabled?: boolean | null
  vnc_view_password?: string
  vnc_control_password?: string
  clear_vnc_view_password?: boolean
  clear_vnc_control_password?: boolean
}

export interface MachineList {
  machines: Machine[]
}

export interface Support {
  active: boolean
  needed: boolean
  expires?: number
  by_name?: string
  on_behalf?: boolean
  reason?: string
}

export interface Info {
  machine_id: number
  /** módulos do cliente desta máquina (para o "ver como o cliente") */
  client_modules?: string[]
  /** logo e cores do cliente desta máquina (para o "ver como o cliente") */
  client_brand?: Brand | null
  kind: MachineKind
  client?: string
  client_id?: number | null
  machine_name: string
  /** Só para conta mãe e técnico (fora do "ver como o cliente"). */
  opcua_url?: string
  simulate: boolean
  profile?: 'chy' | 'chy_painel' | 'em63' | 'ads' | 'inovance'
  vnc?: boolean
  vnc_control?: boolean
  /** Família do painel (biblioteca de manuais e vídeos): chy, br, beckhoff, inovance. */
  painel?: string
  poll_seconds: number
  kpi_meta: Record<string, { label: string; unit: string; group: string }>
  zones: Zone[]
  support?: Support
}

export type Point = [number, number | null]

export interface History {
  since: number
  series: Record<string, Point[]>
}

export interface Production {
  since: number
  bucket_seconds: number
  per_bucket: [number, number][]
  bad_per_bucket: [number, number][]
  produced: number
  bad: number
  avg_cycle: number | null
}

export interface AlarmEvent {
  tag: string
  label: string
  started: number
  ended: number | null
  last_seen: number | null // alarme aberto sem comunicação: hora da última leitura
}

export interface Alarms {
  online: boolean
  active: { tag: string; label: string }[]
  monitored: number
  events: AlarmEvent[]
}

export interface TagRow {
  tag: string
  label: string
  value: number | string | null
  unit: string
}

export interface VncStatus {
  panel: { state: 'idle' | 'connecting' | 'connected' | 'error'; mode: 'view' | 'control'; error: string | null }
  viewers: number
  role: 'view' | 'control' | null
  control_available: boolean
  timeout: number
  controller: { me: boolean; peer?: string; label?: string; since: number | null; seconds_left: number } | null
  events?: { time: number; text: string }[]
  /** Só na Beckhoff: estado da ponte que abre o CERHost (Wine) e o serve pelo hub VNC. */
  bridge?: { state: 'stopped' | 'missing' | 'starting' | 'connecting' | 'connected' | 'error'; error: string | null }
  /** Autorização de suporte do cliente (máquina em preparação: needed = false). */
  support?: Support
  open?: boolean
}

/** Evento disparado em qualquer 401 fora do login: o App volta para a tela de login. */
export const SESSAO_EXPIRADA = 'sessao-expirada'

function checkSession(res: Response, url: string) {
  if (res.status === 401 && !url.startsWith('/api/login')) window.dispatchEvent(new Event(SESSAO_EXPIRADA))
}

export async function getJson<T>(url: string): Promise<T> {
  const res = await fetch(url, { credentials: 'same-origin' })
  checkSession(res, url)
  if (!res.ok) throw new ApiError(await errorMessages(res), res.status)
  return res.json() as Promise<T>
}

/** Traduz o corpo de erro do FastAPI ({detail: texto} ou {detail: [{loc, msg}]}) em frases para a tela. */
export async function errorMessages(res: Response): Promise<string[]> {
  try {
    const body = await res.json()
    if (typeof body?.detail === 'string') return [body.detail]
    if (Array.isArray(body?.detail)) {
      return body.detail.map((d: { loc?: unknown[]; msg?: string }) => {
        const campo = Array.isArray(d.loc) ? String(d.loc[d.loc.length - 1] ?? '') : ''
        return campo ? `${campo}: ${d.msg ?? 'valor inválido'}` : (d.msg ?? 'valor inválido')
      })
    }
  } catch {
    /* corpo vazio ou não-JSON */
  }
  return [`O servidor respondeu ${res.status}`]
}

export class ApiError extends Error {
  messages: string[]
  status: number
  constructor(messages: string[], status = 0) {
    super(messages.join(' · '))
    this.messages = messages
    this.status = status
  }
}

export async function send<T>(method: string, url: string, body?: unknown): Promise<T> {
  const res = await fetch(url, {
    method,
    credentials: 'same-origin',
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  checkSession(res, url)
  if (!res.ok) throw new ApiError(await errorMessages(res), res.status)
  return (res.status === 204 ? undefined : await res.json()) as T
}

/** Endereço de uma rota da máquina; `asClient` = "ver como o cliente" (`?as=cliente`). */
export function machineUrl(id: number, path: string, asClient = false): string {
  const url = `/api/machines/${id}${path}`
  return asClient ? `${url}${url.includes('?') ? '&' : '?'}as=cliente` : url
}

export const listMachines = () => getJson<MachineList>('/api/machines')
export const listClients = () => getJson<ClientRow[]>('/api/clients')
export const saveMachine = (m: MachineInput, id?: number) =>
  id === undefined ? send<Machine>('POST', '/api/machines', m) : send<Machine>('PUT', `/api/machines/${id}`, m)
export const deleteMachine = (id: number) => send<void>('DELETE', `/api/machines/${id}`)
/** Envia a imagem da máquina (PNG, JPG ou WebP) direto no corpo. */
export async function uploadMachineImage(id: number, file: File): Promise<void> {
  const res = await fetch(`/api/machines/${id}/image`, { method: 'PUT', credentials: 'same-origin', headers: { 'Content-Type': file.type }, body: file })
  if (!res.ok) throw new ApiError(await errorMessages(res))
}
export const deleteMachineImage = (id: number) => send<void>('DELETE', `/api/machines/${id}/image`)

export const savePeripheral = (machineId: number, p: PeripheralInput, id?: number) =>
  id === undefined
    ? send<Peripheral>('POST', `/api/machines/${machineId}/peripherals`, p)
    : send<Peripheral>('PUT', `/api/peripherals/${id}`, p)
/** Painel que a Senhora Chen mandou mostrar na conversa (a tela busca os dados). */
export type ChenPanel =
  | { tipo: 'dashboard'; machine_id: number; horas: number }
  | { tipo: 'grafico'; machine_id: number; horas: number; variaveis: string[]; comparar: boolean }
  | { tipo: 'fabrica'; periodo: 'hoje' | '24h' | '7d' | '30d' }

export const askAssistant = (messages: { role: 'user' | 'assistant'; content: string }[], machineId: number | null) =>
  send<{ reply: string; tools_used: string[]; model: string; provider: string; fontes?: LibSource[]; paineis?: ChenPanel[]; servicos?: ServiceSource[] }>('POST', '/api/assistant/chat', { messages, machine_id: machineId })

/** Serviço do Auvo parecido com a pergunta (só a equipe recebe). */
export interface ServiceSource { task_id: number; data: string; tipo: string; cliente: string; tecnico: string; url: string }

// ---- manuais e vídeos de cada painel ------------------------------------
export type LibStatus = 'aguardando' | 'transcrevendo' | 'pronto' | 'sem_transcricao'
export interface LibSegment { ini: number; fim: number; texto: string; pt?: string }
export interface LibItem {
  id: string
  familia: string
  familia_nome: string
  tipo: 'video' | 'documento'
  titulo: string
  arquivo: string
  nome_original: string
  enviado_em: number
  tamanho: number
  idioma: string
  status: LibStatus
  erro: string
  duracao: number | null
  tem_transcricao: boolean
  tem_texto: boolean
  transcricao?: LibSegment[]
}
export interface LibList { familias: Record<string, string>; painel_aberto: string | null; transcreve: boolean; max_mb: number; pode_editar?: boolean; itens: LibItem[] }
/** Vídeo/manual que a Senhora Chen citou: vira botão que abre no minuto (ou na página). */
export interface LibSource { familia: string; id: string; titulo: string; tipo: 'video' | 'documento'; minuto?: string | null; segundos?: number | null; pagina?: number | null }
export const libFileUrl = (it: { familia: string; id: string }, download = false) =>
  `/api/biblioteca/${it.familia}/${it.id}/arquivo${download ? '?download=1' : ''}`
export const libLink = (machineId: number, s: { familia: string; id: string; segundos?: number | null }) =>
  `#/m/${machineId}/biblioteca?f=${s.familia}&i=${encodeURIComponent(s.id)}${s.segundos ? `&t=${s.segundos}` : ''}`
export const getLibItem = (familia: string, id: string) => getJson<LibItem>(`/api/biblioteca/${familia}/${id}`)
export const updateLibItem = (familia: string, id: string, changes: { titulo?: string; familia?: string }) =>
  send<LibItem>('PATCH', `/api/biblioteca/${familia}/${id}`, changes)
export const deleteLibItem = (familia: string, id: string) => send<void>('DELETE', `/api/biblioteca/${familia}/${id}`)
export const retranscribeLibItem = (familia: string, id: string) => send<{ status: string }>('POST', `/api/biblioteca/${familia}/${id}/transcrever`)
export async function setLibTranscript(familia: string, id: string, file: File): Promise<LibItem> {
  const res = await fetch(`/api/biblioteca/${familia}/${id}/transcricao`, { method: 'PUT', body: file })
  if (!res.ok) throw new ApiError(await errorMessages(res))
  return res.json() as Promise<LibItem>
}
/** Envia o arquivo direto no corpo, com progresso (vídeos são grandes). */
export function uploadLibFile(familia: string, file: File, titulo: string, onProgress: (frac: number) => void): Promise<LibItem> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `/api/biblioteca/${familia}?nome=${encodeURIComponent(file.name)}&titulo=${encodeURIComponent(titulo)}`)
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded / e.total) }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) { resolve(JSON.parse(xhr.responseText) as LibItem); return }
      let msg = `O servidor respondeu ${xhr.status}`
      try { const b = JSON.parse(xhr.responseText); if (typeof b?.detail === 'string') msg = b.detail } catch { /* sem corpo */ }
      reject(new ApiError([msg]))
    }
    xhr.onerror = () => reject(new ApiError(['A conexão caiu durante o envio. Tente de novo.']))
    xhr.send(file)
  })
}
/** Voz -> texto: manda o áudio gravado direto no corpo (sem multipart). */
export async function transcribeAudio(audio: Blob): Promise<string> {
  const res = await fetch('/api/assistant/transcribe', {
    method: 'POST', headers: { 'Content-Type': audio.type || 'audio/webm' }, body: audio,
  })
  if (!res.ok) throw new ApiError(await errorMessages(res))
  return ((await res.json()) as { text: string }).text
}
export const deletePeripheral = (id: number) => send<void>('DELETE', `/api/peripherals/${id}`)

export const saveMold = (m: MoldInput, id?: number) =>
  id === undefined ? send<Mold>('POST', '/api/molds', m) : send<Mold>('PUT', `/api/molds/${id}`, m)
export const deleteMold = (id: number) => send<void>('DELETE', `/api/molds/${id}`)
export const mountMold = (machineId: number, moldId: number | null) =>
  send<{ current: MoldMount | null; history: MoldMount[] }>('PUT', `/api/machines/${machineId}/mold`, { mold_id: moldId })

export interface Stop {
  id: number
  started: number
  ended: number | null
  open: boolean
  duration: number
  reason: string | null
  reason_label: string | null
  auto: boolean
  detail: string
  note: string
}

export interface StopReason { code: string; label: string; active: boolean; planned: boolean }

export interface Stops {
  since: number
  stops: Stop[]
  summary: { reason: string | null; label: string; seconds: number; count: number }[]
  total_seconds: number
  unclassified: number
}

export const classifyStop = (machineId: number, id: number, reason: string | null, note: string) =>
  send<Stop>('PUT', `/api/machines/${machineId}/stops/${id}`, { reason, note })
export const addStopReason = (label: string) => send<StopReason>('POST', '/api/stop-reasons', { label })
export const updateStopReason = (code: string, changes: { label?: string; active?: boolean; planned?: boolean }) =>
  send<StopReason>('PUT', `/api/stop-reasons/${code}`, changes)

export interface ParamChange { id: number; ts: number; tag: string; label: string; help?: string | null; old: string | null; new: string | null }
export interface ParamChanges { changes: ParamChange[]; ignored: { tag: string; label: string }[] }
export const setParamIgnored = (machineId: number, tag: string, ignored: boolean) =>
  send<{ tag: string; ignored: boolean }>('PUT', `/api/machines/${machineId}/param-ignore`, { tag, ignored })

export type OrderStatus = 'fila' | 'andamento' | 'pausada' | 'concluida'
export interface Order {
  id: number
  code: string
  product: string
  planned: number
  machine_id: number
  machine_name: string | null
  mold_id: number | null
  mold: { code: string; name: string; active_cavities: number } | null
  due: number | null
  notes: string
  status: OrderStatus
  produced: number
  remaining: number
  progress: number
  over: number
  created_at: number
  started_at: number | null
  finished_at: number | null
  rate_per_hour: number | null
  eta_seconds: number | null
}
export type OrderInput = { code: string; product: string; planned: number; machine_id: number; mold_id: number | null; due: number | null; notes: string }
export const saveOrder = (o: OrderInput, id?: number) =>
  id === undefined ? send<Order>('POST', '/api/orders', o) : send<Order>('PUT', `/api/orders/${id}`, o)
export const deleteOrder = (id: number) => send<void>('DELETE', `/api/orders/${id}`)
export const orderAction = (id: number, action: 'start' | 'pause' | 'resume' | 'finish' | 'move', direction?: number) =>
  send<Order>('POST', `/api/orders/${id}/${action}`, action === 'move' ? { direction } : undefined)

export interface Oee {
  start: number; end: number; label: string
  availability: number | null; performance: number | null; quality: number | null; oee: number | null
  monitored_seconds: number; planned_seconds: number; planned_stop_seconds: number; unplanned_stop_seconds: number
  no_comm_seconds: number; run_seconds: number; cycles: number; ideal_seconds: number; pieces: number; bad: number
  warnings: string[]
  day?: string
}

/** Busca uma URL e repete a cada `everyMs`. */
export const testMachine = (id: number) =>
  send<{ online: boolean; latency_ms: number | null }>('POST', `/api/machines/${id}/test`)

/**
 * Busca uma URL e repete a cada `everyMs`. `dataUrl` diz de qual URL veio `data`: ao trocar a
 * URL (outra máquina, "ver como o cliente"), quem precisa pode ignorar o dado da URL anterior.
 */
export function usePoll<T>(url: string | null, everyMs = 30000) {
  const [got, setGot] = useState<{ data: T | null; url: string | null }>({ data: null, url: null })
  const [error, setError] = useState<string | null>(null)
  const [status, setStatus] = useState<number | null>(null)
  const load = useCallback(async () => {
    if (!url) return
    try {
      const data = await getJson<T>(url)
      setGot({ data, url })
      setError(null)
      setStatus(null)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      setStatus(e instanceof ApiError ? e.status : null)
    }
  }, [url])
  useEffect(() => {
    load()
    const id = window.setInterval(load, everyMs)
    return () => window.clearInterval(id)
  }, [load, everyMs])
  const set = useCallback((data: T | null) => setGot({ data, url }), [url])
  return { data: got.data, dataUrl: got.url, error, status, reload: load, set }
}

/** WebSocket fechado pelo servidor: sem login (4401) ou máquina que o usuário não vê (4404). */
export const WS_SEM_LOGIN = 4401
export const WS_NAO_ENCONTRADA = 4404

/**
 * Valores ao vivo de UMA máquina pelo WebSocket; se ele cair, tenta de novo e usa o /live
 * enquanto isso. Cada aba acompanha a sua máquina, sem atrapalhar as outras.
 */
export function useLive(machineId: number | null, asClient = false) {
  const [live, setLive] = useState<Live | null>(null)
  const [linked, setLinked] = useState(false)
  const [gone, setGone] = useState(false)
  const retry = useRef<number | undefined>(undefined)

  useEffect(() => {
    let socket: WebSocket | null = null
    let stopped = false
    let poll: number | undefined
    setLive(null)
    setGone(false)
    if (machineId === null) return

    const fallback = async () => {
      try {
        setLive(await getJson<Live>(machineUrl(machineId, '/live', asClient)))
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) setGone(true)
      }
    }

    const open = () => {
      const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
      const q = asClient ? '?as=cliente' : ''
      socket = new WebSocket(`${proto}://${window.location.host}/ws/machines/${machineId}${q}`)
      socket.onopen = () => {
        setLinked(true)
        window.clearInterval(poll)
      }
      socket.onmessage = (ev) => setLive(JSON.parse(ev.data) as Live)
      socket.onclose = (ev) => {
        setLinked(false)
        if (stopped) return
        if (ev.code === WS_SEM_LOGIN) {
          window.dispatchEvent(new Event(SESSAO_EXPIRADA))
          return
        }
        if (ev.code === WS_NAO_ENCONTRADA) {
          setGone(true)
          return
        }
        window.clearInterval(poll)
        poll = window.setInterval(fallback, 5000)
        retry.current = window.setTimeout(open, 5000)
      }
    }
    fallback()
    open()
    return () => {
      stopped = true
      window.clearTimeout(retry.current)
      window.clearInterval(poll)
      socket?.close()
    }
  }, [machineId, asClient])

  return { live, linked, gone }
}

export function num(v: number | string | null | undefined): number | null {
  return typeof v === 'number' && Number.isFinite(v) ? v : null
}

/* ---- conta mãe: clientes, usuários e registros ---------------------------------- */
export interface UserRow {
  id: number
  username: string
  name: string
  role: 'mae' | 'tecnico' | 'cliente'
  client_id: number | null
  client_name: string
  active: boolean
  has_totp: boolean
}

export interface AuditRow {
  time: number
  user_name: string | null
  role: string | null
  client_id: number | null
  action: string
  machine_id: number | null
  ip: string
  detail: string | null
  highlight: boolean
}

export const saveClient = (body: { name?: string; active?: boolean; modules?: string[] }, id?: number) =>
  id === undefined ? send<ClientRow>('POST', '/api/clients', body) : send<ClientRow>('PUT', `/api/clients/${id}`, body)
export const saveBrand = (id: number, primary: string | null, menu: string | null) =>
  send<ClientRow>('PUT', `/api/clients/${id}/brand`, { primary, menu })
export async function uploadClientLogo(id: number, logo: Blob): Promise<void> {
  const res = await fetch(`/api/clients/${id}/logo`, { method: 'PUT', credentials: 'same-origin', headers: { 'Content-Type': logo.type }, body: logo })
  checkSession(res, `/api/clients/${id}/logo`)
  if (!res.ok) throw new ApiError(await errorMessages(res), res.status)
}
export const deleteClientLogo = (id: number) => send<void>('DELETE', `/api/clients/${id}/logo`)
export const saveUser = (body: Partial<Omit<UserRow, 'id' | 'client_name' | 'has_totp'>> & { password?: string }, id?: number) =>
  id === undefined ? send<UserRow>('POST', '/api/users', body) : send<UserRow>('PUT', `/api/users/${id}`, body)
export const resetPassword = (id: number, password: string) => send<void>('POST', `/api/users/${id}/password`, { password })
export interface NotifyPrefs {
  alarms: boolean
  daily: { on: boolean; hour: number }
  weekly: { on: boolean; weekday: number; hour: number }
  monthly: { on: boolean; hour: number }
  machines: 'all' | number[]
}
export interface NotifySettings { email: string; prefs: NotifyPrefs; smtp_ready: boolean }
export const getMyNotifications = () => getJson<NotifySettings>('/api/me/notifications')
export const saveMyNotifications = (email: string, prefs: NotifyPrefs) =>
  send<NotifySettings>('PUT', '/api/me/notifications', { email, prefs })
export const sendTestEmail = () => send<{ to: string }>('POST', '/api/me/notifications/test')
export interface ApiKeyRow {
  id: number; client_id: number; client_name: string; name: string; prefix: string
  machines: 'all' | number[]; modules: string[]; module_labels: string[]
  created: number; created_by: string; expires: number | null; revoked_at: number | null; last_used: number | null
}
export interface ApiKeysList { keys: ApiKeyRow[]; modules: string[]; module_labels: Record<string, string>; expires_choices: (number | null)[] }
export const listApiKeys = () => getJson<ApiKeysList>('/api/api-keys')
export const createApiKey = (body: { name: string; client_id: number; machines: 'all' | number[]; modules: string[]; expires_days: number | null }) =>
  send<ApiKeyRow & { key: string }>('POST', '/api/api-keys', body)
export const revokeApiKey = (id: number) => send<void>('DELETE', `/api/api-keys/${id}`)
export const changeMyPassword = (current: string, next: string) => send<void>('POST', '/api/me/password', { current, new: next })

/* ---- tela ao vivo: autorização do cliente e controle ----------------------------- */
export const authorizeSupport = (machineId: number, body: { minutes?: number; on_behalf?: boolean; reason?: string } = {}) =>
  send<{ support: Support; expires: number }>('POST', `/api/machines/${machineId}/support`, body)
export const endSupport = (machineId: number) => send<{ ok: boolean; support: Support }>('DELETE', `/api/machines/${machineId}/support`)
export const vncControl = (machineId: number, body: { sid: string; action: 'take' | 'release'; password?: string; code?: string }) =>
  send<{ ok: boolean; message?: string }>('POST', `/api/machines/${machineId}/vnc/control`, body)
// ---- Auvo: tarefas dos técnicos ----
export interface AuvoStatus {
  enabled: boolean
  message?: string
  running?: boolean
  last_sync?: number | null
  last_error?: string | null
  last_error_at?: number | null
  tasks?: number
}

export interface AuvoTask {
  task_id: number
  creation_date: string
  task_date: string
  task_type: string
  responsible: string
  customer: string
  orientation: string
  report: string
  pendency: string
  finished: number
  task_url: string
}

export interface AuvoTasks {
  start: string
  end: string
  tasks: AuvoTask[]
  options: { responsible: string[]; customer: string[]; task_type: string[] }
}

export const syncAuvo = (days?: number) =>
  send<{ ok: boolean; tasks: number }>('POST', `/api/auvo/sync${days ? `?days=${days}` : ''}`)

/** Turnos e tempo mínimo de parada da máquina (OEE): equipe e o cliente da máquina ajustam. */
export interface OeeSettings { stop_min_seconds: number; shifts: string }
export const saveOeeSettings = (machineId: number, s: Partial<OeeSettings>) =>
  send<OeeSettings>('PUT', `/api/machines/${machineId}/oee-settings`, s)
