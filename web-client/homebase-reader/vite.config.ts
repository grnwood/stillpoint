import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { resolve } from 'node:path'

// Experimental read-only build: separate origin, no legacy service worker/caches.
export default defineConfig({
  plugins: [react()],
  server: { host: '127.0.0.1' },
  build: { outDir: 'dist-homebase-reader', rollupOptions: { input: resolve(process.cwd(),'index.html') } },
})
