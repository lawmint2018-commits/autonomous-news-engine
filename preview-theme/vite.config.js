import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// `vite build --mode artifact` inlines fonts so the build is fully self-contained.
export default defineConfig(({ mode }) => ({
  base: './',
  plugins: [react()],
  build: {
    target: 'es2022',
    assetsInlineLimit: mode === 'artifact' ? 200_000 : 4096,
    cssCodeSplit: false,
  },
}));
