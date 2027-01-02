/**
 * icons.js — shared icon registry for UIElements shell primitives.
 *
 * Icons are file-based SVGs imported under UIElements/assets/icons/<set-name>.
 */

import { SVG_ICON_SETS, svgIconUrl, svgIconImg, svgIconMask } from './svgicons.js';

export { fileIconForPath };

// Back-compat alias.
export const ICON_SETS = SVG_ICON_SETS;

// Set each service's asset here. The dashboard, bars and browser tab all
// resolve the same service key. Shared artwork uses the same definition.
const brain      = ['brain-svgrepo-com', 'Gentlecons'];
const microscope = ['microscope-svgrepo-com'];

const assets = {
  korestack:         ['layer-group-svgrepo-com'],
  koreagent:         ['circuit-svgrepo-com'],
  koreagent2:        ['atom-svgrepo-com'],
  koreagentlab:      ['flask-round-potion-svgrepo-com'],
  koredirect:        brain,
  korellm:           ['bolt-svgrepo-com'],
  koreagentnetwork:  ['signs-post-svgrepo-com'],
  koredata:          ['database-svgrepo-com'],
  korefeed:          ['square-rss-svgrepo-com'],
  korelibrary:       ['book-user-svgrepo-com'],
  korereference:     ['graduation-hat-alt-1-svgrepo-com'],
  korerag:           ['truck-svgrepo-com'],
  korescrape:        ['dna-svgrepo-com'],
  koregraph:         ['chart-network-svgrepo-com'],
  koretex:           brain,
  koredocs:          ['pen-square-svgrepo-com'],
  korecode:          ['square-terminal-svgrepo-com'],
  korecomms:         ['send-alt-1-svgrepo-com'],
  korechat:          ['message-circle-chat-svgrepo-com'],
  koreliveweb:       ['globe-alt-outline-svgrepo-com'],
  koretest:          microscope,
  korecron:          ['alarm-clock-alt-svgrepo-com'],
  koredoc:           ['text-size-svgrepo-com'],
  textedit:          ['text-svgrepo-com'],
  koresheet:         ['table-list-alt-svgrepo-com'],
  korediag:          ['draw-square-svgrepo-com'],
  korefile:          ['class-16-svgrepo-com'],
  get koredatagateway() { return this.koredata; },
  koretest2:         microscope,
  koreunittest:      microscope,
};

function makePackIcon(iconName, setName = 'dazzle-line') {
  return (size = 12) => svgIconMask(iconName, {
    setName,
    size,
    className: 'kcui-icon kcui-icon--mask',
    color: 'var(--kcui-icon-color, currentColor)',
    alt: '',
  });
}

function iconMap(create) {
  return Object.freeze(Object.fromEntries(
    Object.entries(assets).map(([key, asset]) => [key, create(...asset)]),
  ));
}

export const ICON_FILES  = iconMap(name => name);
export const SUITE_ICONS = iconMap(makePackIcon);
const iconUrls           = iconMap(svgIconUrl);

export function setServiceFavicon(key) {
  if (!Object.hasOwn(iconUrls, key)) return;
  const link = document.querySelector('link[rel="icon"]') || document.createElement('link');
  link.rel  = 'icon';
  link.type = 'image/svg+xml';
  link.href = iconUrls[key];
  if (!link.isConnected) document.head.append(link);
}

// Preserve existing named imports for file pickers and other consumers.
export const {
  korestack:         KORESTACK_ICON,
  koreagent:         KOREAGENT_ICON,
  koreagent2:        KOREAGENT2_ICON,
  koredirect:        KOREDIRECT_ICON,
  korellm:           KORELLM_ICON,
  koreagentnetwork:  KOREAGENTNETWORK_ICON,
  koredata:          KOREDATA_ICON,
  korefeed:          KOREFEED_ICON,
  korelibrary:       KORELIBRARY_ICON,
  korereference:     KOREREFERENCE_ICON,
  korerag:           KORERAG_ICON,
  korescrape:        KORESCRAPE_ICON,
  koregraph:         KOREGRAPH_ICON,
  koretex:           KORETEX_ICON,
  koredocs:          KOREDOCS_ICON,
  korecode:          KORECODE_ICON,
  korecomms:         KORECOMMS_ICON,
  korechat:          KORECHAT_ICON,
  koreliveweb:       KORELIVEWEB_ICON,
  koretest:          KORETEST_ICON,
  korecron:          KORECRON_ICON,
  koredoc:           KOREDOC_FILE_ICON,
  textedit:          TEXTEDIT_FILE_ICON,
  koresheet:         KORESHEET_FILE_ICON,
  korediag:          korediag_FILE_ICON,
  korefile:          KOREFILE_ICON,
} = SUITE_ICONS;

export const ACTION_ICONS = {
  start: makePackIcon('arrow-right-svgrepo-com'),
  stop: makePackIcon('circle-xmark-svgrepo-com'),
  restart: makePackIcon('refresh-cw-alt-svgrepo-com'),
};

/**
 * Returns an SVG icon for a given file path based on extension.
 * KoreDocs file types are explicit; unknowns fall back to KOREFILE_ICON.
 */
function fileIconForPath(path, size = 12) {
  if (!path) return KOREFILE_ICON(size);
  const lower = path.toLowerCase();
  if (lower.endsWith('.txt')) return TEXTEDIT_FILE_ICON(size);
  if (lower.endsWith('.koredoc') || lower.endsWith('.md') || lower.endsWith('.markdown')) return KOREDOC_FILE_ICON(size);
  if (lower.endsWith('.koresheet') || lower.endsWith('.csv') || lower.endsWith('.tsv') || lower.endsWith('.xlsx')) return KORESHEET_FILE_ICON(size);
  if (lower.endsWith('.korediag') || lower.endsWith('.drawio') || lower.endsWith('.mermaid')) return korediag_FILE_ICON(size);
  return KOREFILE_ICON(size);
}

export function resolveIcon(icons, key, size) {
  const icon = icons[key];
  if (typeof icon === 'function') return icon(size);
  if (typeof icon === 'string') return icon;
  return '';
}

// Back-compat aliases so older imports continue to work.
export function iconSetUrl(iconName, setName = 'dazzle-line') {
  return svgIconUrl(iconName, setName);
}

export function iconSetImg(iconName, options = {}) {
  return svgIconImg(iconName, options);
}

export function iconSetMask(iconName, options = {}) {
  return svgIconMask(iconName, options);
}
