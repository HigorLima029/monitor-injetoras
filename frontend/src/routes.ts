/* Endereços do Monitor (hash):
 * #/maquinas            lista de máquinas
 * #/moldes              moldes (cliente: só os dele; equipe: todos, com filtro)
 * #/ordens              ordens de produção (cliente: só das máquinas dele)
 * #/auvo                tarefas dos técnicos no Auvo (só equipe)
 * #/comparar            comparar máquinas (cliente: só as dele)
 * #/fabrica             painel da fábrica para TV (cliente: só as dele)
 * #/chen                Senhora Chen sem máquina aberta (fábrica toda ou máquina escolhida ali)
 * #/m/<id>/<pagina>     uma máquina (cada aba pode estar numa máquina diferente)
 * #/clientes, #/usuarios, #/registros, #/api   só conta mãe
 * #/conta              minha conta (trocar a própria senha)
 */
export const MACHINE_PAGE_IDS = ['geral', 'chen', 'biblioteca', 'painel', 'tela', 'temperaturas', 'producao', 'paradas', 'parametros', 'relatorios', 'alarmes', 'variaveis'] as const
export type MachinePageId = typeof MACHINE_PAGE_IDS[number]
export type AdminPageId = 'clientes' | 'usuarios' | 'registros' | 'api'
export type Route = { kind: 'maquinas' } | { kind: 'moldes' } | { kind: 'ordens' } | { kind: 'auvo' } | { kind: 'comparar' } | { kind: 'fabrica' } | { kind: 'chen' } | { kind: 'conta' } | { kind: 'm'; id: number; page: MachinePageId } | { kind: AdminPageId }

export function parseRoute(hash: string): Route {
  // o que vem depois de '?' é da página (ex.: biblioteca?f=chy&i=...&t=72)
  const parts = hash.replace(/^#\/?/, '').split('?')[0].split('/').filter(Boolean)
  if (parts[0] === 'm' && /^\d+$/.test(parts[1] ?? '')) {
    const page = (MACHINE_PAGE_IDS as readonly string[]).includes(parts[2] ?? '') ? (parts[2] as MachinePageId) : 'geral'
    return { kind: 'm', id: Number(parts[1]), page }
  }
  if (parts[0] === 'clientes' || parts[0] === 'usuarios' || parts[0] === 'registros' || parts[0] === 'api') return { kind: parts[0] }
  if (parts[0] === 'conta') return { kind: 'conta' }
  if (parts[0] === 'moldes') return { kind: 'moldes' }
  if (parts[0] === 'ordens') return { kind: 'ordens' }
  if (parts[0] === 'auvo') return { kind: 'auvo' }
  if (parts[0] === 'comparar') return { kind: 'comparar' }
  if (parts[0] === 'fabrica') return { kind: 'fabrica' }
  if (parts[0] === 'chen') return { kind: 'chen' }
  return { kind: 'maquinas' }
}

export const machineHref = (id: number, page: MachinePageId = 'geral') => `#/m/${id}/${page}`
