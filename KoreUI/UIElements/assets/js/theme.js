const SERVICE_THEMES = {
  korestack: { accent: '#6eb5ff', accent2: '#9fd0ff' },
  koreagent: { accent: '#66f0c9', accent2: '#9af7de' },
  koreagent2: {
    accent: 'var(--kcui-service-koreagent2)',
    accent2: 'color-mix(in srgb, var(--kcui-service-koreagent2) 65%, white)',
  },
  koredirect: {
    accent: 'var(--kcui-service-koredirect)',
    accent2: 'color-mix(in srgb, var(--kcui-service-koredirect) 65%, white)',
  },
  koreagentlab: { accent: '#89debd', accent2: '#b7f8de' },
  korellm: {
    accent: 'var(--kcui-service-korellm)',
    accent2: 'color-mix(in srgb, var(--kcui-service-korellm) 65%, white)',
  },
  koreagentnetwork: {
    accent: 'var(--kcui-service-koreagentnetwork)',
    accent2: 'color-mix(in srgb, var(--kcui-service-koreagentnetwork) 65%, white)',
  },
  korechat: { accent: '#59d7ff', accent2: '#93e7ff' },
  koredata: { accent: '#a78bfa', accent2: '#c8b4ff' },
  koreliveweb: { accent: '#7cc6ff', accent2: '#b0e0ff' },
  koredocs: { accent: '#ffd166', accent2: '#ffe3a3' },
  korecomms: { accent: '#ff8fab', accent2: '#ffb4c8' },
  korecode: { accent: '#7ee081', accent2: '#b4f0b6' },
};

const APP_THEME_KEYS = {
  koredoc: 'koredocs',
  koresheet: 'koredocs',
  korediag: 'koredocs',
  korefile: 'koredocs',
};

export function resolveThemeKey(key) {
  if (!key) return null;
  const normalized = String(key).trim().toLowerCase();
  return APP_THEME_KEYS[normalized] || normalized;
}

export function themeFor(key) {
  return SERVICE_THEMES[resolveThemeKey(key)] || null;
}

export function applyTheme(target, key) {
  const theme = themeFor(key);
  const el = target || document?.documentElement || null;
  if (!theme || !el) return theme;

  el.style.setProperty('--app-accent', theme.accent);
  el.style.setProperty('--app-accent-2', theme.accent2);
  el.style.setProperty('--accent', theme.accent);
  el.style.setProperty('--accent-2', theme.accent2);

  if (typeof document !== 'undefined' && el === document.documentElement && document.body) {
    document.body.dataset.koreTheme = resolveThemeKey(key) || '';
  }
  return theme;
}

export function serviceThemes() {
  return Object.fromEntries(
    Object.entries(SERVICE_THEMES).map(([key, value]) => [key, { ...value }]),
  );
}
