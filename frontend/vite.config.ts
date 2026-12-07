import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// Proxy /api to FastAPI so the browser talks to one origin in dev.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': 'http://localhost:8000',
    },
  },
})
