// Fonctions partagées : formats français et graphiques Chart.js
const COULEURS = ['#9a4f3c','#3e6e8e','#c9a227','#5b8a5e','#8a5a8f','#c46e3c','#4d4d4d','#79a7b8','#b88a7a','#a3b86c'];
const fmtEuros = v => (v == null || isNaN(v)) ? '–' :
  Number(v).toLocaleString('fr-FR', {style:'currency', currency:'EUR'});
const fmtNombre = v => (v == null || isNaN(v)) ? '–' : Number(v).toLocaleString('fr-FR', {maximumFractionDigits:2});
const echapper = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function formatUnite(unite) {
  if (unite === 'euros') return fmtEuros;
  if (unite === 'pourcentage') return v => fmtNombre(v) + ' %';
  return fmtNombre;
}

/** Graphique générique.
 *  type : barres | barres_empilees | barres_horizontales | lignes | camembert */
function graphique(canvas, {type='barres', etiquettes=[], series=[], unite='euros'}) {
  const f = formatUnite(unite);
  const camembert = type === 'camembert';
  const ds = series.map((s, i) => ({
    label: s.nom, data: s.valeurs,
    backgroundColor: camembert ? etiquettes.map((_, j) => COULEURS[j % COULEURS.length]) :
      (type === 'lignes' ? COULEURS[i % COULEURS.length] + '22' : COULEURS[i % COULEURS.length]),
    borderColor: camembert ? '#fff' : COULEURS[i % COULEURS.length],
    borderWidth: type === 'lignes' ? 2.5 : 1, tension: .25, fill: false, pointRadius: 3,
    borderRadius: type.startsWith('barres') ? 3 : 0,
  }));
  const options = {
    responsive: true, maintainAspectRatio: false,
    plugins: {
      legend: {display: series.length > 1 || camembert, position: 'bottom'},
      tooltip: {callbacks: {label: c => `${c.dataset.label || c.label} : ${f(c.raw)}`}},
    },
  };
  if (!camembert) {
    const horiz = type === 'barres_horizontales';
    options.indexAxis = horiz ? 'y' : 'x';
    const axeValeur = {beginAtZero: true, ticks: {callback: v => f(v)}, stacked: type === 'barres_empilees'};
    const axeCat = {stacked: type === 'barres_empilees', grid: {display: false}};
    options.scales = horiz ? {x: axeValeur, y: axeCat} : {y: axeValeur, x: axeCat};
  }
  return new Chart(canvas, {
    type: camembert ? 'doughnut' : (type === 'lignes' ? 'line' : 'bar'),
    data: {labels: etiquettes, datasets: ds}, options,
  });
}

async function envoyerJSON(url, donnees, methode='POST') {
  const r = await fetch(url, {method: methode, headers: {'Content-Type': 'application/json'},
                              body: JSON.stringify(donnees)});
  let corps = {};
  try { corps = await r.json(); } catch (e) {}
  if (!r.ok) throw new Error(corps.erreur || corps.detail || ('Erreur ' + r.status));
  return corps;
}
