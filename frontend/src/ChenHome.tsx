import { useEffect, useState } from 'react'
import { listMachines, type Machine } from './api'
import { SenhoraChenPage } from './SenhoraChenPage'

const KEY = 'chen.maquina'

/** Senhora Chen pelo menu, sem máquina aberta: pergunta sobre a fábrica toda ou escolhe uma máquina aqui. */
export function ChenHome({ userId, showClient }: { userId: number; showClient: boolean }) {
  const [machines, setMachines] = useState<Machine[]>([])
  const [pick, setPick] = useState<number | null>(() => {
    try { const v = Number(localStorage.getItem(KEY)); return v > 0 ? v : null } catch { return null }
  })
  useEffect(() => {
    let alive = true
    listMachines().then((r) => { if (alive) setMachines(r.machines) }).catch(() => {})
    return () => { alive = false }
  }, [])
  const chosen = machines.find((m) => m.id === pick) ?? null
  const choose = (id: number | null) => {
    setPick(id)
    try { if (id) localStorage.setItem(KEY, String(id)); else localStorage.removeItem(KEY) } catch { /* sem armazenamento */ }
  }
  const sorted = [...machines].sort((a, b) =>
    (showClient ? a.client_name.localeCompare(b.client_name, 'pt-BR') : 0) || a.name.localeCompare(b.name, 'pt-BR'))
  return (
    <>
      <header className="machine-bar">
        <h1>Senhora Chen</h1>
        <label className="picker">
          <span>Máquina</span>
          <select value={chosen?.id ?? ''} onChange={(e) => choose(e.target.value ? Number(e.target.value) : null)}>
            <option value="">Nenhuma: fábrica toda</option>
            {sorted.map((m) => (
              <option key={m.id} value={m.id}>{m.name}{showClient && m.client_name ? ` · ${m.client_name}` : ''}</option>
            ))}
          </select>
        </label>
      </header>
      <SenhoraChenPage key={`${chosen?.id ?? 'fabrica'}-${userId}`} machineId={chosen?.id ?? null}
        machineName={chosen?.name ?? null} userId={userId} />
    </>
  )
}
