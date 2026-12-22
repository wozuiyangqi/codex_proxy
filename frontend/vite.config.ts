import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
export default defineConfig({
  plugins: [vue()],
  build: {
    rollupOptions: {
      output: { manualChunks: { markdown: ['markdown-it', 'highlight.js/lib/common', 'dompurify'] } },
    },
  },
})
