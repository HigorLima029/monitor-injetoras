import { useCallback, useEffect, useRef, useState } from 'react'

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

export type MachineKind = 'chy' | 'em63' | 'ads' | 'demo'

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
  profile: 'chy' | 'em63' | 'ads'
  status?: MachineStatus
  vnc?: boolean
  host?: string
  opcua_port?: number
  namespace?: number | null
  ams_net_id?: string
  ads_port?: number
  vnc_enabled?: boolean
  vnc_port?: number
  notes?: string
  has_view_password?: boolean
  has_control_password?: boolean
  vnc_sem_senha?: boolean
  opcua_url?: string
}

export interface ClientRow {
  id: number
  name: string
  active: boolean
  machines: number
}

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
  kind: MachineKind
  client?: string
  client_id?: number | null
  machine_name: string
  /** Só para conta mãe e técnico (fora do "ver como o cliente"). */
  opcua_url?: string
  simulate: boolean
  profile?: 'chy' | 'em63' | 'ads'
  vnc?: boolean
  vnc_control?: boolean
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
}

export interface Alarms {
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

export const saveClient = (body: { name?: string; active?: boolean }, id?: number) =>
  id === undefined ? send<ClientRow>('POST', '/api/clients', body) : send<ClientRow>('PUT', `/api/clients/${id}`, body)
export const saveUser = (body: Partial<Omit<UserRow, 'id' | 'client_name' | 'has_totp'>> & { password?: string }, id?: number) =>
  id === undefined ? send<UserRow>('POST', '/api/users', body) : send<UserRow>('PUT', `/api/users/${id}`, body)
export const resetPassword = (id: number, password: string) => send<void>('POST', `/api/users/${id}/password`, { password })
export const changeMyPassword = (current: string, next: string) => send<void>('POST', '/api/me/password', { current, new: next })

/* ---- tela ao vivo: autorização do cliente e controle ----------------------------- */
export const authorizeSupport = (machineId: number, body: { minutes?: number; on_behalf?: boolean; reason?: string } = {}) =>
  send<{ support: Support; expires: number }>('POST', `/api/machines/${machineId}/support`, body)
export const endSupport = (machineId: number) => send<{ ok: boolean; support: Support }>('DELETE', `/api/machines/${machineId}/support`)
export const vncControl = (machineId: number, body: { sid: string; action: 'take' | 'release'; password?: string; code?: string }) =>
  send<{ ok: boolean; message?: string }>('POST', `/api/machines/${machineId}/vnc/control`, body)
