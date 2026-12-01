import { defineConfig } from 'vite';
import solid from 'vite-plugin-solid';
import tailwindcss from '@tailwindcss/vite';
import { readFileSync, existsSync } from 'node:fs';

function parseEnvFile(path) {
  if (!existsSync(path)) return {};
  const result = {};
  for (const line of readFileSync(path, 'utf8').split('\n')) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith('#')) continue;
    const eq = trimmed.indexOf('=');
    if (eq === -1) continue;
    result[trimmed.slice(0, eq).trim()] = trimmed.slice(eq + 1).trim();
  }
  return result;
}

export default defineConfig(({ mode }) => {
  const env = parseEnvFile(mode === 'development' ? '.env.dev' : '.env');
  const apiBase  = env.VITE_API_BASE  ?? '';
  const apiProxy = env.VITE_API_PROXY ?? 'http://localhost:8000';

  const proxyRoutes = ['/health', '/devices', '/facts', '/insights', '/readings', '/aggregates'];
  const proxy = apiBase
    ? {}  // absolute URL in api.js — no proxy needed
    : Object.fromEntries(proxyRoutes.map(r => [r, { target: apiProxy, changeOrigin: true }]));

  return {
    plugins: [solid(), tailwindcss()],
    define: {
      'import.meta.env.VITE_API_BASE': JSON.stringify(apiBase),
    },
    server: { proxy },
  };
});