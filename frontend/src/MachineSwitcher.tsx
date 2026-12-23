import { useEffect, useState } from 'react'
import { listMachines, type Machine } from './api'
import { machineHref, type MachinePageId } from './routes'

/** Menu suspenso no topo da máquina: troca para outra máquina mantendo a mesma página aberta. */
export function MachineSwitcher({ currentId, page, showClient }: { currentId: number; page?: MachinePageId; showClient: boolean }) {
  const [machines, setMachines] = useState<Machine[]>([])
  useEffect(() => {
    let alive = true
    listMachines().then((r) => { if (alive) setMachines(r.machines) }).catch(() => {})
    return () => { alive = false }
  }, [])
  if (machines.length < 2) return null
  const sorted = [...machines].sort((a, b) =>
    (showClient ? a.client_name.localeCompare(b.client_name, 'pt-BR') : 0) || a.name.localeCompare(b.name, 'pt-BR'))
  return (
    <label className="picker">
      <span>Trocar de máquina</span>
      <select value={currentId} onChange={(e) => { window.location.hash = machineHref(Number(e.target.value), page).slice(1) }}>
        {sorted.map((m) => (
          <option key={m.id} value={m.id}>{m.name}{showClient && m.client_name ? ` · ${m.client_name}` : ''}</option>
        ))}
      </select>
    </label>
  )
}
