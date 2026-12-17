import { t, locale } from './i18n.js';

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

// Utilisateur connecté ({username, role}) ou null ; partagé entre le routeur et les vues.
export const session = { user: null };

export async function api(path, { method = 'GET', body, keepalive = false } = {}) {
  const headers = {};
  if (method !== 'GET') headers['X-CSRF'] = '1';
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res;
  try {
    res = await fetch('/api' + path, {
      method, headers, keepalive, credentials: 'same-origin',
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, t('Serveur injoignable.'));
  }
  if (res.status === 401 && path !== '/login') {
    session.user = null;
    location.hash = '#/login';
  }
  if (!res.ok) {
    let message = t('Erreur {0}', res.status);
    try {
      const d = (await res.json()).detail;
      if (typeof d === 'string') message = t(d); // messages du serveur (français) : traduits s'ils figurent au dictionnaire
    } catch { /* corps non JSON */ }
    throw new ApiError(res.status, message);
  }
  return res.status === 204 ? null : res.json();
}

export function fmtSize(bytes) {
  if (bytes == null) return '';
  const units = locale === 'fr-FR' ? ['o', 'Ko', 'Mo', 'Go', 'To'] : ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (bytes >= 1024 && i < units.length - 1) { bytes /= 1024; i++; }
  return (i === 0 ? String(bytes) : bytes.toFixed(bytes < 10 ? 1 : 0).replace('.', locale === 'fr-FR' ? ',' : '.')) + ' ' + units[i];
}

export function fmtDate(ts) {
  const d = new Date(ts * 1000);
  const p = (n) => String(n).padStart(2, '0');
  return `${p(d.getDate())}/${p(d.getMonth() + 1)}/${d.getFullYear()}`;
}

export function fmtDuration(seconds) {
  const s = Math.round(seconds || 0), pad = (n) => String(n).padStart(2, '0');
  return s < 3600 ? `${Math.floor(s / 60)}:${pad(s % 60)}` : `${Math.floor(s / 3600)}:${pad(Math.floor(s / 60) % 60)}:${pad(s % 60)}`;
}
