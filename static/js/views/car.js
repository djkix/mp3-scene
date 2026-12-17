// Mode voiture (#/car) : téléphone sur un support, lecture d'un coup d'œil. Pochette, titre et artiste en grand,
// trois très gros boutons (précédent, lecture, suivant) et le favori ; l'écran reste allumé tant que la page est affichée.
// Dans un long mix découpé en chapitres, le morceau en cours est le titre, et précédent / suivant changent de chapitre.
import { api } from '../api.js';
import { el } from '../dom.js';
import { t as tr, locale } from '../i18n.js';
import { coverOf, player } from '../player.js';

const name = (t) => t.title || t.filename || '';

export function render(container) {
  const NO_COVER = '/icons/cover-default.svg'; // même pochette par défaut que le lecteur
  const cover = el('img', { class: 'car-cover', alt: '', onerror: () => { if (!cover.src.endsWith(NO_COVER)) cover.src = NO_COVER; else cover.hidden = true; } });
  const title = el('h1', { class: 'car-title' }), artist = el('p', { class: 'car-artist' });
  // long mix découpé : le morceau en cours en titre, le mix et le numéro du chapitre en dessous
  const chap = el('p', { class: 'car-chapter' });
  const bar = el('div', { class: 'car-progress' }, el('span'));
  const clock = el('p', { class: 'car-clock' });
  const btn = (cls, ico, label, onclick) => el('button', { type: 'button', class: `car-btn ${cls}`, 'data-ico': ico, title: label, 'aria-label': label, onclick });
  const play = btn('car-play', 'play', tr('Lecture'), () => player.toggle());
  const fav = btn('car-fav', null, tr('Ajouter aux favoris'), async () => {
    const t = player.queue.current();
    if (!t || t.nd) return;
    t.favorite = !t.favorite; // optimiste, comme le cœur du lecteur
    player.refresh();
    try { await api(`/favorites/track/${t.id}`, { method: t.favorite ? 'PUT' : 'DELETE' }); } catch { t.favorite = !t.favorite; player.refresh(); }
  });
  const quit = el('button', { type: 'button', class: 'car-quit', 'data-ico': 'back', onclick: () => { if (history.length > 1) history.back(); else location.hash = '#/'; } }, tr('Quitter'));
  const idle = el('p', { class: 'car-idle' }, tr('Rien ne joue pour le moment.'));
  const now = el('div', { class: 'car-now' }, cover, title, artist, chap, bar);
  container.replaceChildren(el('div', { class: 'car' }, el('div', { class: 'car-top' }, quit, clock), idle, now,
    el('div', { class: 'car-controls' }, btn('car-prev', 'prev', tr('Précédent'), () => player.skipChapter(-1) || player.prev()), play,
      btn('car-next', 'next', tr('Suivant'), () => player.skipChapter(1) || player.next())), fav));
  document.body.classList.add('car-on');

  let shown = null;
  function paint() {
    const t = player.queue.current(), on = !player.audio.paused;
    idle.hidden = !!t;
    now.hidden = !t;
    play.dataset.ico = on ? 'pause' : 'play';
    play.setAttribute('aria-label', on ? tr('Pause') : tr('Lecture'));
    fav.textContent = t?.favorite ? '♥︎' : '♡︎';
    fav.setAttribute('aria-pressed', String(!!t?.favorite));
    fav.setAttribute('aria-label', t?.favorite ? tr('Retirer des favoris') : tr('Ajouter aux favoris'));
    if (!t || t.id === shown) return;
    shown = t.id;
    shownChap = undefined;
    cover.hidden = false;
    cover.src = coverOf(t);
    paintChapter();
  }
  let shownChap;
  function paintChapter() {
    const t = player.queue.current(), c = t && player.chapter();
    const key = c ? `${c.n}/${c.text}` : null;
    if (!t || key === shownChap) return;
    shownChap = key;
    title.textContent = c ? c.text : name(t);
    artist.textContent = c ? name(t) : t.artist || '';
    chap.textContent = c ? tr('Chapitre {0} sur {1}', c.n, c.total) : '';
    chap.hidden = !c;
  }
  function tick() {
    const a = player.audio, d = a.duration;
    bar.firstChild.style.width = Number.isFinite(d) && d > 0 ? `${(100 * a.currentTime) / d}%` : '0';
    paintChapter(); // les chapitres arrivent après le début de la piste, et changent en cours d'écoute
    clock.textContent = new Date().toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit' });
  }
  // écran allumé : demandé à l'ouverture et au retour sur la page (il est relâché quand elle passe en arrière-plan)
  let lock = null;
  const wake = () => { if (document.visibilityState === 'visible') navigator.wakeLock?.request('screen').then((l) => { lock = l; }).catch(() => {}); };
  paint(); tick(); wake();
  const timer = setInterval(tick, 1000);
  player.events.addEventListener('change', paint);
  document.addEventListener('visibilitychange', wake);
  return () => {
    clearInterval(timer);
    player.events.removeEventListener('change', paint);
    document.removeEventListener('visibilitychange', wake);
    lock?.release().catch(() => {});
    document.body.classList.remove('car-on');
  };
}
