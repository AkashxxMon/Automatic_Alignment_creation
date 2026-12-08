import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The API runs on 127.0.0.1:8020; proxying /api through the dev server means only one port (5175) has to be
// forwarded when working over SSH, and the frontend can use relative URLs.
export default defineConfig({
  plugins: [react()],
  // maplibre-gl loads its render worker via `new Worker(new URL(...))`; Vite's pre-bundling breaks that URL.
  optimizeDeps: { exclude: ['maplibre-gl'] },
  server: {
    port: 5175,
    strictPort: true,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8020', changeOrigin: true, timeout: 600000, proxyTimeout: 600000 },
    },
  },
})
