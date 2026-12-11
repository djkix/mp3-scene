// Bouton « Partager » : demande au serveur un lien (7 jours). Sur téléphone, la feuille de partage du système
// (WhatsApp, Messages…) ; sur ordinateur, ou si elle est refusée, le lien est copié dans le presse-papiers.
import { api } from './api.js';
import { el } from './dom.js';
import { t as tr } from './i18n.js';
import { player } from './player.js';

const touch = matchMedia('(pointer: coarse)');

async function share(kind, id, title) {
  // morceau Navidrome : identifiant Subsonic (texte) dans `nd`
  const { url } = await api('/share', { method: 'POST', body: kind === 'navidrome' ? { kind, nd: id } : { kind, id } });
  if (navigator.share && touch.matches) {
    try { return await navigator.share({ title, url }); } catch (e) { if (e.name === 'AbortError') return; } // annulé : rien
  }
  try {
    await navigator.clipboard.writeText(url);
    player.flash(tr('Lien copié, valable 7 jours.'));
  } catch { prompt(tr('Lien de partage, valable 7 jours :'), url); } // presse-papiers refusé : on montre le lien
}

// `title` : nom proposé avec le lien ; `icon` : bouton rond sans texte (ligne d'une piste)
export function shareButton(kind, id, title = '', icon = false) {
  const label = kind === 'track' || kind === 'navidrome' ? tr('Partager la piste') : tr('Partager');
  const btn = el('button', { type: 'button', class: icon ? 'icon' : null, 'data-ico': 'share', title: label, 'aria-label': label,
    onclick: async () => {
      btn.disabled = true;
      try { await share(kind, id, title); } catch (err) { player.flash(err.message); }
      btn.disabled = false;
    } }, icon ? '' : tr('Partager'));
  return btn;
}
