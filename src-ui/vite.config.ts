import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { resolve } from 'path'

export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      '@': resolve(__dirname, 'src'),
    },
  },
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8721',
        changeOrigin: true,
      },
      '/socket.io': {
        target: 'http://127.0.0.1:8721',
        changeOrigin: true,
        ws: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    // 生产包不带 sourcemap（它会随 frontendDist 嵌入安装包）；需要调试时设 TAGHIVE_SOURCEMAP=1 再构建
    sourcemap: process.env.TAGHIVE_SOURCEMAP === '1',
  },
})
