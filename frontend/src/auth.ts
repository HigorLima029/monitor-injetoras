import { useCallback, useEffect, useState } from 'react'
import { ApiError, SESSAO_EXPIRADA, errorMessages } from './api'
import type { Brand } from './brand'

export type Role = 'mae' | 'tecnico' | 'cliente'

export interface Me {
  id: number
  username: string
  name: string
  role: Role
  client_id: number | null
  client_name: string
  has_totp: boolean
  /** módulos liberados além da base (equipe: todos) */
  modules: string[]
  /** aparência do cliente (só usuário cliente; equipe: null = padrão Chen Hsong) */
  brand?: Brand | null
}

export const ROLE_LABEL: Record<Role, string> = { mae: 'Conta mãe', tecnico: 'Técnico', cliente: 'Cliente' }

/** Conta mãe e técnico: veem todas as máquinas e os dados de conexão. */
export const isStaff = (me: Me | null) => me?.role === 'mae' || me?.role === 'tecnico'

export type LoginStep = { user: Me } | { need_code: true; ticket: string }

async function post<T>(url: string, body?: unknown): Promise<T> {
  const res = await fetch(url, {
    method: 'POST',
    credentials: 'same-origin',
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!res.ok) throw new ApiError(await errorMessages(res), res.status)
  return (res.status === 204 ? undefined : await res.json()) as T
}

export const login = (username: string, password: string) =>
  post<LoginStep>('/api/login', { username, password })
export const loginCode = (ticket: string, code: string) =>
  post<{ user: Me }>('/api/login/code', { ticket, code })

/** Quem está logado neste navegador. `me` null = mostrar a tela de login. */
export function useMe() {
  const [me, setMe] = useState<Me | null>(null)
  const [loading, setLoading] = useState(true)
  const [offline, setOffline] = useState(false)

  const refresh = useCallback(async () => {
    try {
      const res = await fetch('/api/me', { credentials: 'same-origin' })
      setOffline(false)
      setMe(res.ok ? ((await res.json()) as Me) : null)
    } catch {
      setOffline(true) // servidor fora do ar: não é "sem login"
    } finally {
      setLoading(false)
    }
  }, [])

  const logout = useCallback(async () => {
    try {
      await post<void>('/api/logout')
    } catch {
      /* sessão já tinha caído: tanto faz */
    }
    setMe(null)
  }, [])

  useEffect(() => {
    refresh()
    // qualquer resposta 401 (sessão vencida, usuário desativado) volta para o login
    const expired = () => setMe(null)
    window.addEventListener(SESSAO_EXPIRADA, expired)
    return () => window.removeEventListener(SESSAO_EXPIRADA, expired)
  }, [refresh])

  return { me, loading, offline, refresh, setMe, logout }
}
