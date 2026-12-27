import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'
import tailwindcss from '@tailwindcss/vite'
import fs from 'node:fs'
import path from 'node:path'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    chunkSizeWarningLimit: 1000,
    rolldownOptions: {
      output: {
        codeSplitting: {
          groups: [
            { name: 'react-vendor', test: /[/\\]node_modules[/\\](react|react-dom|react-router-dom)[/\\]/ },
            { name: 'gsap', test: /[/\\]node_modules[/\\]gsap[/\\]/ },
            { name: 'three-core', test: /[/\\]three[/\\]build[/\\]three\.core\.js$/ },
            { name: 'three-renderer', test: /[/\\]three[/\\]build[/\\]three\.module\.js$/ },
            { name: 'three-drei', test: /[/\\]node_modules[/\\]@react-three[/\\]/ },
            { name: 'socket-vendor', test: /[/\\]node_modules[/\\]socket\.io-client[/\\]/ },
          ],
        },
      },
    },
  },
  server: process.env.VITE_HTTPS === '1' ? {
    https: {
      key: fs.readFileSync(path.resolve('../backend/.certs/localhost-key.pem')),
      cert: fs.readFileSync(path.resolve('../backend/.certs/localhost.pem')),
    },
  } : undefined,
})
