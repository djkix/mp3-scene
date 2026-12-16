// Administration de la bibliothèque (#/library) : tableau de bord et contrôle qualité (#/library?tab=quality&kind=…).
import { api, fmtDate, fmtSize } from '../api.js';
import { el, relHref, relName } from '../dom.js';
import { t as tr, catLabel } from '../i18n.js';
import { releaseList } from './releases.js';
import { navBar } from './admin.js';
import { picker, findCover } from './release.js';
import { player } from '../player.js';
import { hasNavidrome } from './groups.js';
import { ndHref } from './tracklist.js';
import { area, columns, donut, shares, stacked } from '../charts.js';

const KINDS = [['no_nfo', 'Sans NFO'], ['no_tags', 'Sans tags'], ['unreadable', 'Pistes illisibles'], ['low_bitrate', 'Débit inférieur à 192 kbit/s'],
  ['no_year', 'Sans année'], ['no_genre', 'Sans genre'], ['no_cover', 'Sans pochette'], ['no_tracks', 'Sans piste'], ['no_artist', 'Sans artiste'],
  ['live_in_singles', 'Lives dans le dossier Singles'], ['dupes', 'Doublons possibles'],
  ['nd_dupes', 'Artistes Navidrome en double']]; // seulement si Navidrome est configuré ; compté à l'ouverture
const tabBtn = (label, on, hash) => el('button', { type: 'button', role: 'tab', 'aria-selected': String(on),
  onclick: () => { location.hash = hash; } }, label);

// Tableau à barres : nom, nombre (barre proportionnelle au plus grand), poids.
// `last` : dernière colonne (poids par défaut ; durée d'écoute pour l'usage). `bar` : faux pour les classements aux
// noms longs (releases, pistes), où la barre ne laisserait qu'une colonne étroite au nom.
// `play` : lance la ligne (bouton de lecture devant le nom).
function block(title, rows, name = (r) => String(r.name), last = (r) => fmtSize(r.size), bar = true, play = null) {
  const max = Math.max(1, ...rows.map((r) => r.n));
  return el('section', {}, el('h2', {}, title), rows.length ? el('table', { class: 'groups bars' }, el('tbody', {}, rows.map((r) => el('tr', {},
    play && el('td', { class: 'go' }, el('button', { type: 'button', class: 'icon', 'data-ico': 'play', title: tr('Lire'), 'aria-label': tr('Lire {0}', r.name), onclick: () => play(r) })),
    el('td', {}, name(r)), bar && el('td', { class: 'bar' }, el('span', { style: `width:${Math.round(100 * r.n / max)}%` })),
    el('td', { class: 'num' }, String(r.n)), el('td', { class: 'num' }, last(r)))))) : el('p', { class: 'status' }, tr('Aucune écoute')));
}

// Tableau de bord : chiffres clés, courbe des écoutes, anneaux des répartitions, colonnes dans le temps, classements.
// La période ne concerne que l'usage (écoutes) ; la bibliothèque est toujours montrée en entier.
const PERIODS = [[7, '7 jours'], [30, '30 jours'], [365, '12 mois'], [0, 'Depuis le début']];
const hours = (s) => (s >= 3600 ? `${Math.round(s / 360) / 10} h` : s >= 60 ? `${Math.round(s / 60)} min` : `${Math.round(s)} s`);
const link = (href, text) => el('a', { href }, text);
// une piste du classement : lue seule, retrouvée dans sa release
async function playTrack(r) {
  if (r.song) return player.playTracks([r.song], 0);
  try {
    const track = (await api(`/releases/${r.release_id}`)).tracks.find((x) => x.id === r.id);
    if (track) player.playTracks([track], 0);
  } catch (err) { player.flash(err.message); }
}
const tile = (label, value) => el('div', { class: 'ad-metric' }, el('span', {}, label), el('b', {}, value));
const panel = (title, ...content) => el('section', { class: 'ad-card' }, el('h3', {}, title), ...content);
// classes de débit : parts d'un tout, de la meilleure à la plus faible
const rateClasses = (rows) => [['320 kbit/s', (k) => k >= 320], ['256 à 319', (k) => k >= 256 && k < 320], ['192 à 255', (k) => k >= 192 && k < 256],
  ['< 192', (k) => k < 192]].map(([name, test]) => ({ name, n: rows.filter((r) => test(Number(r.name))).reduce((n, r) => n + r.n, 0) }));

function stats(box, isDead) {
  const sel = el('select', { 'aria-label': tr('Période'), onchange: () => loadUsage() }, PERIODS.map(([d, label]) => el('option', { value: d }, tr(label))));
  sel.value = '30';
  const status = el('p', { class: 'status', role: 'status' });
  const tiles = el('div', { class: 'ad-metrics st-tiles' }), top = el('div', { class: 'st-row st-wide' }), parts = el('div', { class: 'st-row' }),
    time = el('div', { class: 'st-row' }), genreTime = el('div', { class: 'st-row st-wide' }), ranks = el('div', { class: 'stats' });
  // enrichissements : BPM, chapitres, titres, séries, photos, rattachements (chargés à part, plus lents)
  const extraTiles = el('div', { class: 'ad-metrics st-tiles' }), extraRow = el('div', { class: 'st-row' }), extraRanks = el('div', { class: 'stats' });
  box.replaceChildren(el('div', { class: 'filters' }, sel), status, tiles, top, parts, time, genreTime, ranks,
    el('h2', { class: 'st-sub' }, tr('Enrichissements')), extraTiles, extraRow, extraRanks);
  const d = {};
  const n = (x) => Number(x).toLocaleString();
  function paint() {
    if (isDead()) return;
    const { s, u } = d, wait = '…';
    tiles.replaceChildren(tile(tr('Releases'), s ? n(s.releases) : wait), tile(tr('Pistes'), s ? n(s.tracks) : wait),
      tile(tr('Stocké'), s ? fmtSize(s.size) : wait), tile(tr('Jours de musique'), s ? n(Math.round(s.duration / 8640) / 10) : wait),
      tile(tr('Écoutes'), u ? n(u.plays) : wait), tile(tr('Temps écouté'), u ? hours(u.duration) : wait),
      tile(tr('Comptes actifs'), u ? `${u.active} / ${u.accounts}` : wait), tile(tr('Pistes différentes'), u ? n(u.distinct_tracks) : wait));
    const days = u ? [...u.days].reverse() : []; // du plus ancien au plus récent
    top.replaceChildren(panel(tr('Écoutes par jour'), days.length ? area(tr('Écoutes par jour'), days.map((r) => r.n), days.map((r) => `${r.name} : ${n(r.n)} · ${hours(r.duration)}`)) : el('p', {}, u ? tr('Aucune écoute') : wait),
      days.length ? el('p', { class: 'axis' }, el('span', {}, days[0].name), el('span', {}, days.at(-1).name)) : null),
    panel(tr('Par catégorie'), s ? donut(tr('Par catégorie'), shares(s.categories.map((r) => ({ name: catLabel(r.name), n: r.n, detail: fmtSize(r.size) })), 5, tr('Autres'))) : el('p', {}, wait)));
    parts.replaceChildren(
      panel(tr('Par source'), s ? donut(tr('Par source'), shares(s.sources.map((r) => ({ ...r, detail: fmtSize(r.size) })), 5, tr('Autres'))) : el('p', {}, wait)),
      panel(tr('Pistes par débit'), s ? donut(tr('Pistes par débit'), rateClasses(s.bitrates).filter((r) => r.n)) : el('p', {}, wait)),
      panel(tr('Pistes par format'), s ? donut(tr('Pistes par format'), shares(s.formats.map((r) => ({ name: r.name.toUpperCase(), n: r.n, detail: fmtSize(r.size) })), 5, tr('Autres'))) : el('p', {}, wait)),
      // groupes : les quinze premiers viennent du serveur, le reste de la bibliothèque rejoint « Autres »
      panel(tr('Par groupe'), s ? donut(tr('Par groupe'), [...s.groups.slice(0, 5).map((r) => ({ ...r, detail: fmtSize(r.size) })),
        { name: tr('Autres'), n: Math.max(0, s.releases - s.groups.slice(0, 5).reduce((n, r) => n + r.n, 0)) }].filter((r) => r.n)) : el('p', {}, wait)),
      panel(tr('Genres les plus écoutés'), u ? (u.genres.length ? donut(tr('Genres les plus écoutés'), shares(u.genres, 5, tr('Autres'))) : el('p', {}, tr('Aucune écoute'))) : el('p', {}, wait)));
    const byTime = (title, rows, color) => { // colonnes dans l'ordre du temps, bornes dessous
      const r = [...rows].sort((x, y) => String(x.name).localeCompare(String(y.name)));
      return panel(title, r.length ? columns(title, r.map((x) => x.n), color, r.map((x) => `${x.name} : ${n(x.n)} · ${fmtSize(x.size)}`)) : el('p', {}, wait),
        r.length ? el('p', { class: 'axis' }, el('span', {}, String(r[0].name)), el('span', {}, String(r.at(-1).name))) : null);
    };
    time.replaceChildren(byTime(tr('Par année'), s ? s.years : [], 1), byTime(tr('Ajouts par mois'), s ? s.months : [], 2));
    // frise des genres : part de chaque famille de genres par année de sortie, le reste sous « Autres »
    const gy = s?.genre_years;
    genreTime.replaceChildren(panel(tr('Genres par année'), !gy ? el('p', {}, wait) : gy.years.length < 2 ? el('p', {}, '—') : [
      stacked(tr('Genres par année'), gy.rows, [...gy.genres, tr('Autres')], gy.years.map((y, i) => {
        const t = gy.rows[i].reduce((a, b) => a + b, 0);
        return `${y} : ` + [...gy.genres, tr('Autres')].map((g, k) => `${g} ${Math.round(100 * gy.rows[i][k] / t)} %`).join(' · ');
      })),
      el('p', { class: 'axis' }, el('span', {}, String(gy.years[0])), el('span', {}, String(gy.years.at(-1))))]));
    const t = (r) => hours(r.duration);
    ranks.replaceChildren(...(u ? [block(tr('Artistes les plus écoutés'), u.artists, (r) => link(`#/artists/${encodeURIComponent(r.name)}`, r.name), t),
      block(tr('Releases les plus écoutées'), u.releases, (r) => link(relHref(r.name, r.id), relName(r.name)), t, false,
        (r) => document.dispatchEvent(new CustomEvent('play-release', { detail: { releaseId: r.id } }))),
      block(tr('Pistes les plus écoutées'), u.tracks, (r) => link(r.song ? ndHref(r.song) : relHref(r.release_name, r.release_id), r.name), t, false, playTrack), block(tr('Par utilisateur'), u.users, undefined, t)] : []),
    ...(s ? [block(tr('Par genre'), s.genres), block(tr('Par groupe'), s.groups)] : []));
  }
  const pct = (a, b) => (b ? ` (${Math.round(100 * a / b)} %)` : '');
  function paintExtras(x) {
    if (isDead()) return;
    extraTiles.replaceChildren(tile(tr('Pistes avec BPM'), n(x.bpm) + pct(x.bpm, x.tracks)), tile(tr('Pistes avec tonalité'), n(x.key) + pct(x.key, x.tracks)),
      tile(tr('Releases à chapitres'), n(x.chaptered)), tile(tr('Chapitres'), n(x.chapters)),
      tile(tr('Titres à plusieurs versions'), n(x.titles)), tile(tr('Séries · familles'), `${n(x.series)} · ${n(x.families)}`),
      tile(tr('Photos · logos'), `${n(x.artist_photos)} · ${n(x.label_logos)}`),
      tile(tr('Rattachements'), `${n(x.artist_aliases)} · ${n(x.label_aliases)} · ${n(x.title_aliases)}`));
    extraRow.replaceChildren(panel(tr('Pistes par tempo'), x.bpm_ranges.length
      ? columns(tr('Pistes par tempo'), x.bpm_ranges.map((r) => r.n), 1, x.bpm_ranges.map((r) => `${r.name}–${r.name + 9} BPM : ${n(r.n)}`)) : el('p', {}, tr('Aucun BPM lu.')),
    x.bpm_ranges.length ? el('p', { class: 'axis' }, el('span', {}, `${x.bpm_ranges[0].name} BPM`), el('span', {}, `${x.bpm_ranges.at(-1).name} BPM`)) : null));
    extraRanks.replaceChildren(block(tr('Titres les plus présents'), x.top_titles, undefined, (r) => fmtSize(r.size), false),
      block(tr('Séries les plus fournies'), x.top_series, undefined, () => ''));
  }
  const fail = (err) => { if (!isDead()) status.textContent = err.message; };
  const loadUsage = () => api(`/admin/usage?days=${sel.value}`).then((u) => { d.u = u; paint(); }).catch(fail);
  paint();
  api('/admin/library').then((s) => { d.s = s; paint(); }).catch(fail);
  api('/admin/library/extras').then(paintExtras).catch(() => {}); // facultatif
  loadUsage();
}

// Pistes illisibles : la piste exacte, la raison, et de quoi la retirer de la liste (le fichier n'est jamais touché).
const REASONS = { missing: 'Fichier absent', damaged: 'Fichier abîmé', refused: 'Format refusé par le navigateur', tags: 'Durée et tags illisibles' };
function unreadable(body, isDead, recount) {
  const rows = el('tbody');
  const msg = el('p', { class: 'status', role: 'status' }, tr('Chargement…'));
  const th = (text) => el('th', { scope: 'col' }, text);
  const table = el('div', { class: 'table-wrap' }, el('table', { class: 'groups' },
    el('thead', {}, el('tr', {}, th(tr('Piste')), th(tr('Raison')), th(tr('Signalée le')), th(''))), rows));
  const more = el('button', { type: 'button', hidden: true, onclick: () => load() }, tr('Afficher la suite'));
  const drop = async (path) => {
    try { await api(`/admin/unreadable${path}`, { method: 'DELETE' }); recount(); return true; } catch (err) { player.flash(err.message); return false; }
  };
  const all = el('button', { type: 'button', hidden: true, onclick: async () => {
    if (confirm(tr('Retirer toutes les pistes de cette liste ? Les fichiers ne sont pas supprimés.')) && await drop('')) { rows.replaceChildren(); load(); }
  } }, tr('Vider la liste'));
  body.replaceChildren(el('p', { class: 'hint' }, tr('Retirer une piste de la liste ne supprime pas son fichier. Elle y revient si sa lecture échoue à nouveau.')),
    el('p', { class: 'filters' }, all), table, msg, more);
  async function load() {
    more.disabled = true;
    try {
      const page = await api(`/admin/unreadable?offset=${rows.children.length}`);
      if (isDead()) return;
      rows.append(...page.items.map((x) => {
        const line = el('tr', {},
          el('td', {}, el('span', { class: 'path-text', title: `${x.path}/${x.relpath}` }, x.relpath), el('br'), el('a', { href: relHref(x.release_name, x.release_id) }, relName(x.release_name))),
          el('td', {}, tr(REASONS[x.reason])), el('td', {}, x.at ? fmtDate(x.at) : '—'),
          el('td', {}, el('button', { type: 'button', class: 'icon', title: tr('Retirer de la liste'), 'aria-label': tr('Retirer de la liste'), onclick: async (e) => {
            e.currentTarget.disabled = true;
            if (await drop(`?track_id=${x.id}`)) { line.remove(); if (!rows.children.length) load(); } else line.querySelector('button').disabled = false;
          } }, '✕')));
        return line;
      }));
      more.hidden = !page.has_more;
      all.hidden = !rows.children.length;
      table.hidden = !rows.children.length;
      msg.textContent = rows.children.length ? '' : tr('Aucune piste illisible.');
    } catch (err) { if (!isDead()) msg.textContent = err.message; }
    more.disabled = false;
  }
  load();
}

// Artistes de Navidrome au même nom à un accent ou un signe près. L'application les montre sans toucher aux fichiers :
// c'est dans leurs tags que le nom se corrige.
function ndDupes(body, isDead) {
  const rows = el('tbody'), msg = el('p', { class: 'status', role: 'status' }, tr('Chargement…'));
  const table = el('div', { class: 'table-wrap' }, el('table', { class: 'groups' }, rows));
  const count = () => { msg.textContent = rows.children.length ? tr('{0} noms en double', rows.children.length) : tr('Aucun artiste en double.'); };
  body.replaceChildren(el('p', { class: 'hint' }, tr('Le nom le plus fourni est en premier ; les autres sont à corriger dans les tags des fichiers. Navidrome réunit ensuite les fiches tout seul.')), msg, table);
  api('/navidrome/duplicates').then((list) => {
    if (isDead()) return;
    rows.replaceChildren(...list.map((g) => {
      const line = el('tr', {}, el('td', {}, el('span', { class: 'grp-kinds direct' }, g.names.map((a) =>
        el('a', { class: 'chip', href: `#/navidrome/artist/${encodeURIComponent(a.id)}` }, a.name, el('small', {}, ` ${a.albums}`), a.odd ? el('small', {}, ` ${tr('caractères cachés')}`) : null)))),
      el('td', { class: 'num' }, el('button', { type: 'button', class: 'icon', title: tr('Ce ne sont pas des doublons'), 'aria-label': tr('Ce ne sont pas des doublons'), onclick: async (e) => {
        e.currentTarget.disabled = true;
        try { await api(`/navidrome/duplicates?key=${encodeURIComponent(g.key)}`, { method: 'DELETE' }); line.remove(); count(); }
        catch (err) { player.flash(err.message); line.querySelector('button').disabled = false; }
      } }, '✕')));
      return line;
    }));
    count();
  }).catch((err) => { if (!isDead()) msg.textContent = err.message; });
}

export function render(container, params) {
  let dead = false, dispose = null;
  const quality = params.tab === 'quality';
  const kind = KINDS.some(([k]) => k === params.kind) ? params.kind : KINDS[0][0];
  const body = el('div');
  const kinds = el('div', { class: 'tabs kinds', role: 'tablist', 'aria-label': tr('Contrôle qualité') });
  // même navigation que la page Administration, dont ces deux écrans sont des sections
  container.replaceChildren(el('div', { class: 'page admin' }, navBar(quality ? '#/library?tab=quality' : '#/library'),
    el('div', { class: 'ad-main' }, el('h1', {}, quality ? tr('Contrôle qualité') : tr('Statistiques')),
      ...(quality ? [kinds] : []), body)));
  if (!quality) stats(body, () => dead);
  else {
    // mobile : les mêmes contrôles dans une liste déroulante (le bandeau d'onglets débordait de l'écran)
    const text = (counts, k, label) => (counts && k in counts ? `${tr(label)} (${counts[k]})` : tr(label));
    let nd = kind === 'nd_dupes', last = null;
    const shown = () => KINDS.filter(([k]) => k !== 'nd_dupes' || nd);
    const paint = (counts) => kinds.replaceChildren(
      el('select', { class: 'ad-pick', 'aria-label': tr('Contrôle qualité'), onchange: (e) => { location.hash = `#/library?tab=quality&kind=${e.target.value}`; } },
        shown().map(([k, label]) => el('option', { value: k, selected: k === kind }, text(counts, k, label)))),
      ...shown().map(([k, label]) => tabBtn(text(counts, k, label), k === kind, `#/library?tab=quality&kind=${k}`)));
    paint(null);
    const recount = () => api('/admin/quality').then((c) => { last = c; if (!dead) paint(c); }).catch(() => {});
    recount();
    hasNavidrome().then((on) => { if (on && !nd && !dead) { nd = true; paint(last); } });
    if (kind === 'nd_dupes') { ndDupes(body, () => dead); return () => { dead = true; }; }
    if (kind === 'unreadable') { unreadable(body, () => dead, recount); return () => { dead = true; }; }
    // correction en lot : cocher des releases, puis leur donner le même artiste, la même catégorie ou le même genre
    const list = el('div');
    // tout cocher : toutes les releases de l'onglet, même celles que le défilement n'a pas encore chargées
    const all = el('button', { type: 'button', class: 'pick-btn', onclick: async () => {
      try {
        if (picked.size) picked.clear();
        else (await api(`/admin/quality?kind=${kind}&ids=1`)).ids.forEach((i) => picked.add(i));
      } catch (err) { player.flash(err.message); }
      list.querySelectorAll('.rel-pick').forEach((b) => { b.checked = picked.has(Number(b.value)); });
      onPick();
    } });
    const { pick: picked, onPick, button: fix } = picker((p) => { all.textContent = p.size ? tr('Tout décocher') : tr('Tout cocher'); });
    // sans pochette : la recherche en propose pour chaque release, l'une après l'autre ; une release validée quitte
    // la liste, une release passée y reste (d'où le décalage)
    const refresh = () => dispatchEvent(new HashChangeEvent('hashchange'));
    const review = async (skip = 0) => {
      try {
        const [rel] = (await api(`/admin/quality?kind=no_cover&offset=${skip}&limit=1`)).items;
        if (!rel || dead) return refresh();
        findCover(rel, (saved) => review(saved ? skip : skip + 1), refresh);
      } catch (err) { player.flash(err.message); }
    };
    const covers = kind === 'no_cover' && el('button', { type: 'button', class: 'primary', onclick: () => review() }, tr('Chercher les pochettes'));
    // pochettes automatiques : pour chaque release sans pochette, la première proposition au même artiste et au même
    // titre est validée sans rien demander ; les autres releases restent dans la liste, à voir à la main
    let running = false;
    const auto = kind === 'no_cover' && el('button', { type: 'button', onclick: async () => {
      if (running) { running = false; return; }
      running = true;
      auto.textContent = tr('Arrêter');
      let skip = 0, added = 0;
      try {
        while (running && !dead) {
          const [rel] = (await api(`/admin/quality?kind=no_cover&offset=${skip}&limit=1`)).items;
          if (!rel) break;
          const hit = (await api(`/admin/releases/${rel.id}/cover/search`)).items.find((x) => x.exact);
          const saved = hit && await api(`/admin/releases/${rel.id}/cover/fetch`, { method: 'POST', body: { url: hit.url, sig: hit.sig } }).then(() => true, () => false);
          if (saved) added++; else skip++;
          autoMsg.textContent = tr('{0} pochettes ajoutées, {1} releases à voir à la main…', added, skip);
        }
      } catch (err) { player.flash(err.message); }
      running = false;
      if (dead) return;
      player.flash(tr('{0} pochettes ajoutées, {1} releases à voir à la main.', added, skip));
      refresh();
    } }, tr('Pochettes automatiques'));
    const autoMsg = el('span', { class: 'hint', role: 'status' });
    // sans genre : le genre le plus fréquent de l'artiste ou du label, proposé pour toutes les releases où il est net
    const guess = kind === 'no_genre' && el('button', { type: 'button', class: 'primary', onclick: async () => {
      try {
        const g = await api('/admin/genres/guess');
        if (!g.count) return player.flash(tr('Aucun genre à proposer : ni l’artiste ni le label de ces releases n’a de genre dominant.'));
        const sample = g.sample.map((x) => `${relName(x.name)} → ${x.genre}`).join('\n');
        if (!confirm(tr('{0} releases recevraient le genre le plus fréquent de leur artiste ou de leur label. Exemples :', g.count) + '\n\n' + sample + '\n\n' + tr('Appliquer ces genres ?'))) return;
        guess.disabled = true;
        await api('/admin/genres/guess', { method: 'POST' });
        refresh();
      } catch (err) { player.flash(err.message); guess.disabled = false; }
    } }, tr('Proposer des genres'));
    body.replaceChildren(el('p', { class: 'filters' }, covers, auto, guess, fix, all, autoMsg), list);
    dispose = releaseList(list, (offset, tri) => api(`/admin/quality?kind=${kind}&offset=${offset}&limit=50${tri}`),
      { empty: tr('Aucune release concernée.'), sort: ['name', 'asc'], pick: picked, onPick });
  }
  return () => { dead = true; dispose?.(); };
}
