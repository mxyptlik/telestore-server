import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { fileURLToPath, URL } from 'node:url';

const proxyConfig = {
  target: 'http://127.0.0.1:8000',
  changeOrigin: true,
  bypass: (req) => {
    if (req.headers.accept?.includes('text/html')) {
      return '/index.html';
    }
  }
};

export default defineConfig(({ command }) => ({
  base: command === 'build' ? '/static/' : '/',
  plugins: [react()],
  resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
  server: {
    port: 5173,
    proxy: {
      '/api/v1/ops/': proxyConfig,
      '/auth/password-reset/': proxyConfig,
      '/auth/login/json/': proxyConfig,
      '/auth/signup/json/': proxyConfig,
      '/auth/google/json/': proxyConfig,
      '/auth/logout/': proxyConfig,
      '/auth/csrf/': proxyConfig,
      '/auth/session/': proxyConfig,
      '/auth/me/': proxyConfig,
      '/auth/settings/': proxyConfig,
      '/dashboard/json/': proxyConfig,
      '/dashboard/analytics/json/': proxyConfig,
      '/dashboard/usage/json/': proxyConfig,
      '/api-keys/json/': proxyConfig,
      '/api-key/': proxyConfig,
      '/files/': proxyConfig,
      '/docs/client-library/json/': proxyConfig
    }
  }
}));
