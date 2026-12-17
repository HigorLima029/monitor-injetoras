import { createContext, useContext, useEffect, useState } from 'react'
import type { ThemeChoice } from './theme'

/** Aparência do cliente: cor principal (botões e destaques), cor do menu e logo. null = padrão Chen Hsong. */
export interface Brand {
  client_id?: number
  primary: string | null
  menu: string | null
  logo_v: number | null
}

export const DEFAULT_PRIMARY = '#ff6a13'
export const DEFAULT_MENU = '#0d0e10'
const INK_DARK = '#141518'
const PANEL_LIGHT = '#ffffff'
const PANEL_DARK = '#15171a'

export const BrandContext = createContext<Brand | null>(null)
export const useBrand = () => useContext(BrandContext)

export const isCustom = (b: Brand | null | undefined): b is Brand => !!b && !!(b.primary || b.menu || b.logo_v)

export function logoUrl(b: Brand | null | undefined): string | null {
  return b && b.logo_v && b.client_id !== undefined ? `/api/clients/${b.client_id}/logo?v=${b.logo_v}` : null
}

/* ---- contas de cor (WCAG) ---------------------------------------------------------- */
type Rgb = [number, number, number]
const rgb = (hex: string): Rgb => {
  const n = parseInt(hex.slice(1), 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}
const toHex = (c: Rgb) => '#' + c.map((v) => Math.round(v).toString(16).padStart(2, '0')).join('')
const lum = (hex: string) => {
  const [r, g, b] = rgb(hex).map((v) => {
    const s = v / 255
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}
export function contrast(a: string, b: string): number {
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p)
  return (x + 0.05) / (y + 0.05)
}
const mix = (a: string, b: string, t: number) => {
  const [p, q] = [rgb(a), rgb(b)]
  return toHex([0, 1, 2].map((i) => p[i] + (q[i] - p[i]) * t) as Rgb)
}
/** Texto em cima da cor: preto ou branco, o que ler melhor. */
export const onColor = (bg: string) => (contrast(bg, INK_DARK) >= contrast(bg, '#ffffff') ? INK_DARK : '#ffffff')
/** A cor como texto sobre o fundo: escurece/clareia até ler bem (4,5:1). */
function inkOn(color: string, bg: string): string {
  const toward = lum(bg) > 0.5 ? '#000000' : '#ffffff'
  for (let t = 0; t <= 1; t += 0.05) {
    const c = mix(color, toward, t)
    if (contrast(c, bg) >= 4.5) return c
  }
  return toward
}

/** Avisos para a conta mãe antes de salvar (não impedem: só avisam). */
export function brandWarnings(primary: string | null): string[] {
  const out: string[] = []
  if (primary) {
    if (contrast(primary, onColor(primary)) < 4.5) out.push('Cor principal: o texto dos botões fica difícil de ler.')
    if (contrast(primary, PANEL_LIGHT) < 1.6) out.push('Cor principal muito clara: some no tema claro.')
    if (contrast(primary, PANEL_DARK) < 1.6) out.push('Cor principal muito escura: some no tema escuro.')
  }
  return out
}

/** Menu claro deixa o texto do menu (claro) invisível: esse não dá para salvar. */
export const menuTooLight = (menu: string | null) => !!menu && contrast(menu, '#c9ccd1') < 4.5
export const MENU_CLARO = 'Cor do menu clara demais: o texto do menu é claro e some. Escolha uma cor escura.'

function brandVars(b: Brand, dark: boolean): Record<string, string> {
  const v: Record<string, string> = {}
  if (b.primary) {
    v['--accent'] = b.primary
    v['--on-accent'] = onColor(b.primary)
    v['--accent-ink'] = inkOn(b.primary, dark ? PANEL_DARK : PANEL_LIGHT)
    v['--focus'] = v['--accent-ink']
  }
  if (b.menu) {
    v['--rail'] = b.menu
    v['--rail-active'] = mix(b.menu, '#ffffff', 0.1)
  }
  return v
}

function systemDark() {
  return window.matchMedia('(prefers-color-scheme: dark)').matches
}

/** Aplica as cores do cliente na página inteira (some quando volta para a visão Chen Hsong). */
export function useApplyBrand(b: Brand | null, choice: ThemeChoice) {
  const [sysDark, setSysDark] = useState(systemDark)
  useEffect(() => {
    const mq = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = () => setSysDark(mq.matches)
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])
  const dark = choice === 'dark' || (choice === 'auto' && sysDark)
  const primary = b?.primary ?? null
  const menu = b?.menu ?? null
  useEffect(() => {
    const vars = brandVars({ primary, menu, logo_v: null }, dark)
    const style = document.documentElement.style
    for (const [k, val] of Object.entries(vars)) style.setProperty(k, val)
    return () => { for (const k of Object.keys(vars)) style.removeProperty(k) }
  }, [primary, menu, dark])
}

/** Reduz o logo no navegador (cabe em 480×160, nunca aumenta) e devolve PNG. */
export async function shrinkLogo(file: File): Promise<Blob> {
  if (file.type !== 'image/png' && file.type !== 'image/jpeg') throw new Error('Escolha um logo em PNG ou JPG.')
  const img = await createImageBitmap(file)
  const scale = Math.min(1, 480 / img.width, 160 / img.height)
  const w = Math.max(1, Math.round(img.width * scale))
  const h = Math.max(1, Math.round(img.height * scale))
  const canvas = document.createElement('canvas')
  canvas.width = w
  canvas.height = h
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new Error('Não consegui preparar o logo neste navegador.')
  ctx.drawImage(img, 0, 0, w, h)
  img.close()
  const blob = await new Promise<Blob | null>((ok) => canvas.toBlob(ok, 'image/png'))
  if (!blob) throw new Error('Não consegui preparar o logo neste navegador.')
  if (blob.size > 512 * 1024) throw new Error('Logo grande demais mesmo depois de reduzido (máximo 512 KB).')
  return blob
}
