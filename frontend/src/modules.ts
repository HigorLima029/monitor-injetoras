import { createContext, useContext } from 'react'

/** Módulos liberados na visão atual; `null` = todos (equipe fora do "ver como o cliente").
 * A trava de verdade é no servidor: aqui só se esconde o que o cliente não tem. */
export const ModulesContext = createContext<string[] | null>(null)

export function useHasModule(key: string): boolean {
  const mods = useContext(ModulesContext)
  return mods === null || mods.includes(key)
}

/** Página da máquina → módulo que ela precisa (as que não estão aqui são a base). */
export const PAGE_MODULE: Record<string, string> = {
  chen: 'chen',
  biblioteca: 'biblioteca',
  tela: 'tela',
  paradas: 'paradas',
  parametros: 'parametros',
  relatorios: 'relatorios',
  variaveis: 'variaveis',
}

/** Páginas gerais (menu da esquerda) → módulo. */
export const ROUTE_MODULE: Record<string, string> = {
  moldes: 'moldes',
  ordens: 'ordens',
  fabrica: 'fabrica',
  comparar: 'comparar',
}
