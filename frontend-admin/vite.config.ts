import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

const controlOrigin = 'http://127.0.0.1:8765'
const developmentOrigins = new Set(['http://127.0.0.1:5173', 'http://localhost:5173'])
export default defineConfig({
  plugins: [vue()],
  server: {
    host: '127.0.0.1', port: 5173, strictPort: true,
    proxy: {
      '/api': {
        target: controlOrigin, changeOrigin: true,
        configure(proxy) {
          proxy.on('proxyReq', (request, source) => {
            // 只重写本机开发页面来源；不把任意第三方Origin伪装成控制页面。
            if (developmentOrigins.has(source.headers.origin || '')) request.setHeader('Origin', controlOrigin)
          })
        },
      },
    },
  },
})
