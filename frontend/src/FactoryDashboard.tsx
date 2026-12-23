import { useState } from 'react'
import { FactoryProduction } from './FactoryProduction'
import { FactoryStops } from './FactoryStops'
import { read as readTokens, type Tokens } from './theme'

/** Dashboard da fábrica dentro da conversa da Senhora Chen: os mesmos gráficos do Comparar. */
export function FactoryDashboard({ period }: { period: string }) {
  const [tokens] = useState<Tokens>(() => readTokens())
  return (
    <div className="dash compact chen-fabrica">
      <FactoryProduction query={`period=${period}`} tokens={tokens} />
      <FactoryStops query={`period=${period}`} tokens={tokens} />
      <a className="muted small" href="#/comparar">Abrir o Comparar com a tabela máquina a máquina</a>
    </div>
  )
}
