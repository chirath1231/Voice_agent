import { useCallback, useRef } from 'react'
import { RTVIEvent } from '@pipecat-ai/client-js'
import { useRTVIClientEvent } from '@pipecat-ai/client-react'

export type Mode = 'idle' | 'connecting' | 'listening' | 'user' | 'bot'

/**
 * Animated orb. Audio levels are written straight into a CSS variable
 * (no React re-render per frame) and smoothed so the motion stays fluid.
 */
export function Orb({ mode, onClick }: { mode: Mode; onClick: () => void }) {
  const ref = useRef<HTMLButtonElement>(null)
  const level = useRef(0)

  const setLevel = (raw: number) => {
    level.current = level.current * 0.7 + Math.min(raw * 4, 1) * 0.3
    ref.current?.style.setProperty('--level', level.current.toFixed(3))
  }

  useRTVIClientEvent(
    RTVIEvent.LocalAudioLevel,
    useCallback((l: number) => mode === 'user' && setLevel(l), [mode]),
  )
  useRTVIClientEvent(
    RTVIEvent.RemoteAudioLevel,
    useCallback((l: number) => mode === 'bot' && setLevel(l), [mode]),
  )

  const label = {
    idle: 'Tap to talk',
    connecting: 'Connecting…',
    listening: 'Listening',
    user: 'Hearing you',
    bot: 'Speaking',
  }[mode]

  return (
    <div className={`orb-wrap mode-${mode}`}>
      <span className="ring r1" />
      <span className="ring r2" />
      <span className="ring r3" />
      <button
        ref={ref}
        className="orb"
        onClick={onClick}
        aria-label={mode === 'idle' ? 'Start call' : 'End call'}
      >
        <span className="blob b1" />
        <span className="blob b2" />
        <span className="blob b3" />
        <span className="core" />
      </button>
      <p className="orb-label">{label}</p>
    </div>
  )
}
