import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Для живой разработки: npm run dev проксирует /api и /ws на локальный пульт (:8081).
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': 'http://localhost:8081',
      '/ws': { target: 'ws://localhost:8081', ws: true },
    },
  },
})
