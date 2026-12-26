// LOT 3 (28/11) : capture d'ecran REELLE d'une page modifiee par un ticket, avec Playwright et le Chrome installe.
// node agents/usine/capture.mjs --racine <copie du depot> --page <chemin> --sortie <png> [--mode statique|studio] [--taille 390x844] [--textes "a|b"]
//   statique : sert <racine> en fichiers simples (pages de web/) ; studio : vite build dans <racine>/dist puis server.js sur un port de test.
// Ecrit une ligne JSON : {ok, png, erreurs_page, erreurs_console, textes_manquants, titre}. Code 0 si la capture est faite (le jugement est fait par l'usine).
import http from 'node:http';
import net from 'node:net';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { spawn, spawnSync } from 'node:child_process';
import { chromium } from 'playwright';

const A = Object.fromEntries(process.argv.slice(2).reduce((acc, x, i, t) => (x.startsWith('--') ? [...acc, [x.slice(2), t[i + 1]]] : acc), []));
const racine = path.resolve(A.racine || '.');
const [largeur, hauteur] = String(A.taille || '390x844').split('x').map(Number);
const textes = String(A.textes || '').split('|').map((x) => x.trim()).filter(Boolean);
const mode = A.mode || (String(A.page || '').startsWith('web/') ? 'statique' : 'studio');
const TYPES = { '.html': 'text/html', '.mjs': 'text/javascript', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.png': 'image/png', '.svg': 'image/svg+xml' };

function serveurStatique() {
  return new Promise((ok) => {
    const s = http.createServer((req, res) => {
      const f = path.join(racine, decodeURIComponent(req.url.split('?')[0]));
      if (!f.startsWith(racine) || !fs.existsSync(f) || fs.statSync(f).isDirectory()) { res.writeHead(404); return res.end(); }
      res.writeHead(200, { 'Content-Type': TYPES[path.extname(f)] || 'application/octet-stream' }); fs.createReadStream(f).pipe(res);
    });
    s.listen(0, '127.0.0.1', () => ok({ base: `http://127.0.0.1:${s.address().port}`, fermer: () => s.close() }));
  });
}

async function serveurStudio() {
  const b = spawnSync(process.platform === 'win32' ? 'npx.cmd' : 'npx', ['vite', 'build', '--outDir', path.join(racine, 'dist'), '--emptyOutDir'], { cwd: racine, encoding: 'utf8', shell: true, windowsHide: true });
  if (b.status !== 0) throw new Error('vite build : ' + (b.stdout + b.stderr).slice(-800));
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'usine-capture-'));
  const port = await new Promise((ok, ko) => { const s = net.createServer(); s.on('error', ko); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => ok(p)); }); });   // port libre (l'ancien 3193 fixe pouvait tomber sur un serveur orphelin)
  const srv = spawn(process.execPath, ['server.js'], { cwd: racine, windowsHide: true, env: { ...process.env, PORT: String(port), STUDIO_DATA_DIR: path.join(tmp, 'data'), STUDIO_OUTPUTS_DIR: path.join(tmp, 'outputs'),
    STUDIO_PAUSE_QUEUE: '1', STUDIO_DISQUE_MIN_GO: '1e9', STUDIO_LOG_FILE: path.join(tmp, 'studio.log') } });
  const base = `http://127.0.0.1:${port}`;
  for (let i = 0; i < 80; i++) { try { if ((await fetch(base + '/api/health')).ok) return { base, fermer: () => srv.kill() }; } catch { /* pas pret */ } await new Promise((r) => setTimeout(r, 250)); }
  srv.kill(); throw new Error('server.js de test non demarre');
}

const sortie = path.resolve(A.sortie || 'capture.png');
let serveur, navigateur;
try {
  serveur = mode === 'statique' ? await serveurStatique() : await serveurStudio();
  navigateur = await chromium.launch({ channel: 'chrome' });
  const page = await navigateur.newPage({ viewport: { width: largeur, height: hauteur } });
  const erreursPage = [], erreursConsole = [];
  page.on('pageerror', (e) => erreursPage.push(String(e.message || e)));
  page.on('console', (m) => { if (m.type() === 'error') erreursConsole.push(m.text()); });
  const url = serveur.base + '/' + String(A.page || '').replace(/^\//, '');
  await page.goto(url, { waitUntil: 'networkidle', timeout: 20000 }).catch(() => page.waitForTimeout(3000));
  await page.waitForTimeout(500);
  fs.mkdirSync(path.dirname(sortie), { recursive: true });
  await page.screenshot({ path: sortie });
  const corps = await page.evaluate(() => document.body ? document.body.innerText : '');
  const manquants = textes.filter((t) => !corps.includes(t));
  console.log(JSON.stringify({ ok: true, png: sortie, url, titre: await page.title(), erreurs_page: erreursPage, erreurs_console: erreursConsole.slice(0, 10), textes_manquants: manquants }));
} catch (e) {
  console.log(JSON.stringify({ ok: false, erreur: String(e.message || e).slice(0, 1500) }));
  process.exitCode = 1;
} finally {
  await navigateur?.close(); serveur?.fermer();
}
