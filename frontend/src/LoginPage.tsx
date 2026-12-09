import { AlertTriangle, Factory, LogIn, ShieldCheck } from 'lucide-react'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { ApiError } from './api'
import { login, loginCode, type Me } from './auth'

/**
 * Entrada no Monitor: login e senha; se a conta tem 2º fator, um segundo passo pede o código
 * de 6 dígitos do app autenticador. As mensagens de erro são as do servidor (iguais para
 * usuário inexistente e senha errada).
 */
export function LoginPage({ onLogged, expired }: { onLogged: (me: Me) => void; expired?: boolean }) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [ticket, setTicket] = useState<string | null>(null)
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const codeRef = useRef<HTMLInputElement>(null)

  useEffect(() => { if (ticket) codeRef.current?.focus() }, [ticket])

  const fail = (e: unknown) => setError(e instanceof ApiError ? e.messages.join(' ') : 'Não consegui falar com o servidor. Tente de novo.')

  const submit = async (ev: FormEvent) => {
    ev.preventDefault()
    if (busy) return
    setError(null)
    if (!ticket && (!username.trim() || !password)) { setError('Informe o usuário e a senha.'); return }
    if (ticket && !/^\d{6}$/.test(code.trim())) { setError('O código tem 6 números.'); return }
    setBusy(true)
    try {
      if (!ticket) {
        const r = await login(username.trim(), password)
        if ('need_code' in r) { setTicket(r.ticket); setPassword('') } else onLogged(r.user)
      } else {
        const r = await loginCode(ticket, code.trim())
        onLogged(r.user)
      }
    } catch (e) {
      // ticket vencido (5 min): volta para o usuário e senha
      if (ticket && e instanceof ApiError && e.messages.some((m) => m.includes('Entre de novo'))) { setTicket(null); setCode('') }
      fail(e)
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="login-page">
      <form className="panel login-card" onSubmit={submit} noValidate aria-labelledby="login-title">
        <div className="login-brand">
          <Factory size={28} aria-hidden="true" />
          <div><strong id="login-title">Monitor de Injetoras</strong><span>Entre para ver as suas máquinas</span></div>
        </div>
        {expired && !error && (
          <div className="banner" role="status"><AlertTriangle size={18} aria-hidden="true" /><p>Sua sessão terminou. Entre de novo.</p></div>
        )}
        {error && (
          <div className="banner error" role="alert"><AlertTriangle size={18} aria-hidden="true" /><p>{error}</p></div>
        )}
        {!ticket ? (
          <>
            <label className="field">
              <span>Usuário</span>
              <input autoComplete="username" autoFocus value={username} onChange={(e) => setUsername(e.target.value)} />
            </label>
            <label className="field">
              <span>Senha</span>
              <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
            </label>
            <button type="submit" className="btn primary" disabled={busy}><LogIn size={16} aria-hidden="true" />{busy ? 'Entrando…' : 'Entrar'}</button>
          </>
        ) : (
          <>
            <p className="muted small" style={{ margin: 0 }}>
              <ShieldCheck size={14} aria-hidden="true" /> Digite o código de 6 números do app autenticador do celular.
            </p>
            <label className="field">
              <span>Código</span>
              <input ref={codeRef} inputMode="numeric" autoComplete="one-time-code" maxLength={6}
                value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))} />
            </label>
            <div className="form-actions">
              <button type="submit" className="btn primary" disabled={busy}>{busy ? 'Conferindo…' : 'Confirmar'}</button>
              <button type="button" className="btn" onClick={() => { setTicket(null); setCode(''); setError(null) }}>Voltar</button>
            </div>
          </>
        )}
        <p className="muted small" style={{ margin: 0 }}>Somente leitura: o Monitor nunca altera a máquina.</p>
      </form>
    </main>
  )
}
