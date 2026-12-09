// Mini-lecteur flottant (ordinateur, Chrome et Edge) : une petite fenêtre toujours au premier plan, avec la pochette,
// le titre, l'artiste, la progression et les boutons précédent / lecture / suivant. Elle pilote le lecteur de la page.
import { el } from './dom.js';
import { t as tr } from './i18n.js';
import { coverOf, player } from './player.js';

let win = null;

export async function openMini() {
  if (win) { win.focus(); return; }
  win = await globalThis.documentPictureInPicture.requestWindow({ width: 360, height: 120 });
  const doc = win.document;
  // mêmes feuilles de style et même thème que la page : pictos et couleurs identiques
  for (const l of document.querySelectorAll('link[rel="stylesheet"]')) doc.head.append(el('link', { rel: 'stylesheet', href: l.href }));
  Object.assign(doc.documentElement.dataset, document.documentElement.dataset);
  doc.title = 'Mp3 Scene';
  const NO_COVER = '/icons/cover-default.svg';
  const cover = el('img', { class: 'mini-cover', alt: '', onerror: () => { if (!cover.src.endsWith(NO_COVER)) cover.src = NO_COVER; } });
  const title = el('b', { class: 'mini-title' }), artist = el('span', { class: 'mini-artist' });
  const bar = el('div', { class: 'mini-progress' }, el('span'));
  const btn = (ico, label, onclick) => el('button', { type: 'button', class: 'icon', 'data-ico': ico, title: label, 'aria-label': label, onclick });
  const play = btn('play', tr('Lecture'), () => player.toggle());
  doc.body.className = 'mini';
  doc.body.append(cover, el('div', { class: 'mini-text' }, title, artist,
    el('div', { class: 'mini-controls' }, btn('prev', tr('Précédent'), () => player.prev()), play, btn('next', tr('Suivant'), () => player.next()))), bar);

  let shown;
  const paint = () => {
    const t = player.queue.current(), on = !player.audio.paused;
    play.dataset.ico = on ? 'pause' : 'play';
    play.setAttribute('aria-label', on ? tr('Pause') : tr('Lecture'));
    if (t?.id === shown) return;
    shown = t?.id;
    cover.src = t ? coverOf(t) : NO_COVER;
    title.textContent = t ? t.title || t.filename || '' : tr('Rien ne joue pour le moment.');
    artist.textContent = t?.artist || '';
  };
  const tick = () => {
    const a = player.audio, d = a.duration;
    bar.firstChild.style.width = Number.isFinite(d) && d > 0 ? `${(100 * a.currentTime) / d}%` : '0';
  };
  paint(); tick();
  const timer = setInterval(tick, 1000);
  player.events.addEventListener('change', paint);
  win.addEventListener('pagehide', () => {
    clearInterval(timer);
    player.events.removeEventListener('change', paint);
    win = null;
  });
}
