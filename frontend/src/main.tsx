import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { PipecatClient } from '@pipecat-ai/client-js'
import { PipecatClientAudio, PipecatClientProvider } from '@pipecat-ai/client-react'
import { SmallWebRTCTransport } from '@pipecat-ai/small-webrtc-transport'
import './index.css'
import App from './App.tsx'
import Dashboard from './Dashboard.tsx'

// /a/<slug> is the call page clients open from a shared link; everything else
// is the owners' dashboard.
const callSlug = window.location.pathname.match(/^\/a\/([\w-]+)\/?$/)?.[1]

const client = new PipecatClient({
  transport: new SmallWebRTCTransport(),
  enableMic: true,
  enableCam: false,
})

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {/* The dashboard's "Voice Agent" page uses the same call client. */}
    <PipecatClientProvider client={client}>
      {callSlug ? <App slug={callSlug} /> : <Dashboard />}
      <PipecatClientAudio />
    </PipecatClientProvider>
  </StrictMode>,
)
