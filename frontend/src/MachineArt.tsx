import { ImagePlus, Trash2 } from 'lucide-react'
import { useRef, useState } from 'react'
import { ApiError, deleteMachineImage, uploadMachineImage } from './api'
import type { Machine } from './api'

/** Desenho genérico de injetora (contorno simples), usado enquanto a máquina não tem imagem. */
export function GenericMachine() {
  return (
    <svg className="machine-generic" viewBox="0 0 320 120" role="img" aria-label="Injetora (desenho genérico)">
      {/* base */}
      <rect x="8" y="92" width="304" height="14" rx="2" className="g-base" />
      <rect x="20" y="106" width="10" height="8" className="g-base" /><rect x="290" y="106" width="10" height="8" className="g-base" />
      {/* unidade de fechamento */}
      <rect x="18" y="42" width="34" height="50" rx="2" className="g-body" />
      <rect x="112" y="42" width="30" height="50" rx="2" className="g-body" />
      <line x1="52" y1="52" x2="112" y2="52" className="g-bar" /><line x1="52" y1="82" x2="112" y2="82" className="g-bar" />
      <rect x="66" y="46" width="22" height="42" rx="1" className="g-accent" />
      {/* proteção */}
      <rect x="54" y="36" width="56" height="56" rx="2" className="g-guard" />
      {/* unidade de injeção */}
      <rect x="142" y="60" width="96" height="14" rx="3" className="g-barrel" />
      <rect x="236" y="50" width="56" height="42" rx="2" className="g-body" />
      <polygon points="182,60 196,60 202,30 176,30" className="g-accent" />
      <rect x="170" y="22" width="38" height="9" rx="2" className="g-body" />
      {/* painel */}
      <rect x="22" y="12" width="26" height="24" rx="2" className="g-panel" />
      <line x1="35" y1="36" x2="35" y2="42" className="g-bar" />
    </svg>
  )
}

/** Imagem da máquina (render oficial ou foto); só a conta mãe (`canEdit`) troca e remove. */
export function MachineArt({ m, onChanged, canEdit = false }: { m: Machine; onChanged: () => void; canEdit?: boolean }) {
  const input = useRef<HTMLInputElement>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [broken, setBroken] = useState(false)

  const pick = async (file: File | undefined) => {
    if (!file) return
    setBusy(true); setErr('')
    try {
      await uploadMachineImage(m.id, file)
      setBroken(false)
      onChanged()
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : 'Não consegui enviar a imagem.')
    } finally {
      setBusy(false)
      if (input.current) input.current.value = ''
    }
  }
  const remove = async () => {
    setBusy(true); setErr('')
    try { await deleteMachineImage(m.id); onChanged() } catch { setErr('Não consegui remover a imagem.') } finally { setBusy(false) }
  }

  const hasImage = !!m.image_v && !broken
  return (
    <div className="machine-art">
      {hasImage
        ? <img src={`/api/machines/${m.id}/image?v=${m.image_v}`} alt={`Imagem da máquina ${m.name}`} onError={() => setBroken(true)} />
        : <GenericMachine />}
      {canEdit && <div className="machine-art-tools">
        <button type="button" className="btn icon" disabled={busy} onClick={() => input.current?.click()}
          aria-label={hasImage ? `Trocar imagem de ${m.name}` : `Colocar imagem em ${m.name}`} title={hasImage ? 'Trocar imagem' : 'Colocar imagem (PNG, JPG ou WebP)'}>
          <ImagePlus size={15} aria-hidden="true" />
        </button>
        {hasImage && (
          <button type="button" className="btn icon" disabled={busy} onClick={remove}
            aria-label={`Remover imagem de ${m.name}`} title="Remover imagem (volta o desenho genérico)">
            <Trash2 size={15} aria-hidden="true" />
          </button>
        )}
      </div>}
      <input ref={input} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={(e) => pick(e.target.files?.[0])} />
      {err && <p className="machine-art-err" role="alert">{err}</p>}
    </div>
  )
}
