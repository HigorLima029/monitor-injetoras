import { useCallback, useEffect, useRef, useState } from 'react'

const MAX_MS = 30000 // pergunta falada: até 30 s
const TIPOS = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus']

/** O navegador só libera o microfone em https ou em localhost. */
export const micSupported = () =>
  typeof window !== 'undefined' && window.isSecureContext && !!navigator.mediaDevices?.getUserMedia &&
  typeof MediaRecorder !== 'undefined'

/** Grava uma pergunta do microfone. start() começa; stop() termina e entrega o áudio em onDone. */
export function useRecorder(onDone: (audio: Blob) => void, onError: (msg: string) => void) {
  const [recording, setRecording] = useState(false)
  const rec = useRef<MediaRecorder | null>(null)
  const timer = useRef<number | undefined>(undefined)

  const stop = useCallback(() => {
    window.clearTimeout(timer.current)
    if (rec.current && rec.current.state !== 'inactive') rec.current.stop()
  }, [])

  const start = useCallback(async () => {
    if (!micSupported()) { onError('O microfone só funciona com o Monitor aberto em https ou em localhost.'); return }
    let stream: MediaStream
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } })
    } catch {
      onError('Não consegui usar o microfone. Libere a permissão no cadeado da barra de endereço.')
      return
    }
    const mimeType = TIPOS.find((t) => MediaRecorder.isTypeSupported(t))
    const r = new MediaRecorder(stream, mimeType ? { mimeType } : undefined)
    const parts: Blob[] = []
    r.ondataavailable = (e) => { if (e.data.size) parts.push(e.data) }
    r.onstop = () => {
      stream.getTracks().forEach((t) => t.stop())
      setRecording(false)
      rec.current = null
      const audio = new Blob(parts, { type: (r.mimeType || mimeType || 'audio/webm').split(';')[0] })
      if (audio.size > 1000) onDone(audio)
      else onError('Não ouvi nada. Clique no microfone, fale a pergunta e clique de novo para enviar.')
    }
    rec.current = r
    r.start()
    setRecording(true)
    timer.current = window.setTimeout(stop, MAX_MS)
  }, [onDone, onError, stop])

  useEffect(() => () => stop(), [stop])
  return { recording, start, stop }
}

/** Tira marcação (asteriscos, #, listas) para a leitura em voz alta soar natural. */
function paraFala(text: string) {
  return text
    .replace(/[*_`#>|]/g, '')
    .replace(/^\s*[-•]\s+/gm, '')
    .replace(/\bOEE\b/g, 'O E E')
    .replace(/\s*\n+\s*/g, '. ')
    .replace(/\.\s*\./g, '.')
}

function vozPtBr(): SpeechSynthesisVoice | undefined {
  const vozes = window.speechSynthesis.getVoices()
  const br = vozes.filter((v) => v.lang.replace('_', '-').toLowerCase().startsWith('pt-br'))
  return br.find((v) => /google|francisca|luciana|natural/i.test(v.name)) ?? br[0] ??
    vozes.find((v) => v.lang.toLowerCase().startsWith('pt'))
}

/** Lê respostas em voz alta com a voz do próprio navegador (de graça, sem internet). */
export function useSpeaker() {
  const supported = typeof window !== 'undefined' && 'speechSynthesis' in window
  const [speaking, setSpeaking] = useState(false)

  useEffect(() => {
    if (!supported) return
    window.speechSynthesis.getVoices() // alguns navegadores só carregam a lista depois do 1º pedido
    return () => window.speechSynthesis.cancel()
  }, [supported])

  const speak = useCallback((text: string) => {
    if (!supported || !text.trim()) return
    window.speechSynthesis.cancel()
    const u = new SpeechSynthesisUtterance(paraFala(text))
    u.lang = 'pt-BR'
    const v = vozPtBr()
    if (v) u.voice = v
    u.rate = 1.05
    u.onend = u.onerror = () => setSpeaking(false)
    setSpeaking(true)
    window.speechSynthesis.speak(u)
  }, [supported])

  const silence = useCallback(() => { if (supported) window.speechSynthesis.cancel(); setSpeaking(false) }, [supported])
  return { supported, speaking, speak, silence }
}
