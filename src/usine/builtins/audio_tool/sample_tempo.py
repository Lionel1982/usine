# Sample Lab - analyse du tempo (CPU, numpy). Remplace l'ancienne estimation par enveloppe RMS, qui renvoyait la
# borne de recherche (200 BPM) sur plusieurs sources reelles.
#
# Principes (chacun issu d'une defaillance MESUREE, pas d'une intuition) :
#   - detection par FLUX SPECTRAL (augmentations d'energie par bande), sensible aux attaques, contrairement a un RMS ;
#   - « y a-t-il une pulsation ? » est decide par DEUX criteres cumules, car aucun ne suffit seul :
#       (1) periodicite statistique : pic d'autocorrelation compare a celui du meme flux MELANGE par blocs (z-score) ;
#           elimine le bruit blanc/rose et les sources non rythmiques reelles ;
#       (2) niveau absolu de nouveaute : elimine les signaux tenus (sinus, nappe) dont le fenetrage cree un battement
#           parfaitement regulier mais non musical (z-score eleve a tort, flux 50 a 100 fois plus faible qu'un rythme) ;
#   - on renvoie TOUJOURS un tempo ET une confiance ; sans pulsation, tempo = None (« inconnu ») plutot qu'un chiffre faux ;
#   - on liste les candidats (octaves, ternaire) : le choix final appartient au composeur ou a l'utilisateur.
import numpy as np

Z_MIN = 8.0                 # separation mesuree : signaux pulses z in [11, 100], non pulses z <= 3.3 (hors sinus/nappe, traites par le flux)
FLUX_MIN = 2.5              # signaux pulses flux >= 3.8 ; sinus 0.045, nappe 1.03
BPM_MIN, BPM_MAX = 60.0, 200.0
HOP, FEN = 256, 1024
SR_ANALYSE = 22050
BANDES = [(200.0, 2000.0), (2000.0, 8000.0)]     # medium + aigu : un grave tenu ne porte pas de pulsation
N_PERM = 24


def flux_spectral(x, sr=SR_ANALYSE, n=FEN, hop=HOP, bandes=None):
    """Flux spectral log-compresse. bandes=None -> un flux global ; sinon une liste [(f0,f1),...] -> un flux par bande."""
    fen = np.hanning(n).astype(np.float32)
    nb = 1 + (len(x) - n) // hop
    if nb < 4:
        return None, sr / hop
    fr = np.fft.rfftfreq(n, 1.0 / sr)
    sels = [None] if bandes is None else [(fr >= a) & (fr < b) for a, b in bandes]
    out = np.zeros((len(sels), nb), dtype=np.float32)
    prev = None
    for i in range(nb):
        sp = np.log1p(10.0 * np.abs(np.fft.rfft(x[i * hop:i * hop + n] * fen)))
        if prev is not None:
            d = np.maximum(sp - prev, 0.0)
            for k, s in enumerate(sels):
                out[k, i] = d.sum() if s is None else d[s].sum()
        prev = sp
    return (out[0] if bandes is None else out), sr / hop


def _detendre(f, fps):
    fl = max(int(fps * 0.5), 1)
    return np.maximum(f - np.convolve(f, np.ones(fl) / fl, mode='same'), 0.0)


def _autocorr(f):
    if not f.any():
        return None
    ac = np.correlate(f, f, 'full')[len(f) - 1:]
    return ac / ac[0]


def _pic_plage(ac, fps, bpm_min, bpm_max):
    lo, hi = max(int(fps * 60.0 / bpm_max), 2), min(int(fps * 60.0 / bpm_min), len(ac) - 1)
    return float(ac[lo:hi].max()) if hi > lo else 0.0


def force_periodicite(total, fps, bpm_min=BPM_MIN, bpm_max=BPM_MAX, n_perm=N_PERM, graine=11):
    """z-score du pic d'autocorrelation reel par rapport a celui du flux melange par blocs de 250 ms."""
    ac = _autocorr(_detendre(total, fps))
    if ac is None:
        return 0.0
    reel = _pic_plage(ac, fps, bpm_min, bpm_max)
    rng = np.random.default_rng(graine)
    bloc = max(int(fps * 0.25), 2)
    nb = len(total) // bloc
    if nb < 4:
        return 0.0
    perms = []
    for _ in range(n_perm):
        idx = rng.permutation(nb)
        v = _autocorr(_detendre(np.concatenate([total[i * bloc:(i + 1) * bloc] for i in idx]), fps))
        perms.append(_pic_plage(v, fps, bpm_min, bpm_max) if v is not None else 0.0)
    perms = np.array(perms)
    return float((reel - perms.mean()) / (perms.std() + 1e-9))


def octaves_plausibles(bpm, bpm_min=BPM_MIN, bpm_max=BPM_MAX):
    """Tempos equivalents a `bpm` (meme pulsation comptee a une autre echelle) dans la plage utile, tries."""
    out = []
    for f in (0.25, 0.5, 1.0, 2.0, 4.0):
        v = bpm * f
        if bpm_min <= v <= bpm_max:
            out.append(round(v, 1))
    return out


def choisir_octave(bpm_source, bpm_cible, bpm_min=BPM_MIN, bpm_max=BPM_MAX):
    """Parmi les octaves de bpm_source, celle dont le rapport a bpm_cible est le plus proche de 1 (calage minimal, donc le moins
    de deformation audio). Retourne {bpmRetenu, rapport, octave} ; rapport = bpm_cible / bpmRetenu (facteur d'etirement)."""
    cands = octaves_plausibles(bpm_source, 1.0, 1000.0)
    if not cands:
        return None
    meilleur = min(cands, key=lambda v: abs(np.log(bpm_cible / v)))
    return {'bpmRetenu': meilleur, 'rapport': round(bpm_cible / meilleur, 4), 'octave': round(meilleur / bpm_source, 2)}


def analyser_tempo(x, sr=SR_ANALYSE, bpm_min=BPM_MIN, bpm_max=BPM_MAX):
    """x : signal mono float a sr Hz. Retourne {bpm, confiance, candidats, periodeSec, fiable, zScore, fluxMoyen, raison?}."""
    duree = len(x) / float(sr)
    base = {'bpm': None, 'confiance': 0.0, 'candidats': [], 'periodeSec': None, 'fiable': False, 'zScore': 0.0, 'fluxMoyen': 0.0, 'dureeAnalyseeSec': round(duree, 2)}
    if duree < 4.0:
        return {**base, 'raison': 'trop court pour estimer un tempo (< 4 s)'}
    if float(np.sqrt((x ** 2).mean())) < 1e-4:
        return {**base, 'raison': 'signal quasi silencieux'}
    fl, fps = flux_spectral(x, sr, bandes=BANDES)
    if fl is None:
        return {**base, 'raison': 'signal trop court'}
    total = fl.sum(axis=0)
    flux_moyen = float(total.mean())
    z = force_periodicite(total, fps, bpm_min, bpm_max)
    base.update(zScore=round(z, 1), fluxMoyen=round(flux_moyen, 3))
    if flux_moyen < FLUX_MIN:
        return {**base, 'raison': 'aucune attaque nette (signal tenu ou continu : nouveaute %.2f < %.1f)' % (flux_moyen, FLUX_MIN)}
    if z < Z_MIN:
        return {**base, 'raison': 'pas de pulsation reguliere distinguable du hasard (z = %.1f < %.0f)' % (z, Z_MIN)}
    ac = _autocorr(_detendre(total, fps))
    lags = np.arange(max(int(fps * 60.0 / bpm_max), 2), min(int(fps * 60.0 / bpm_min), len(ac) - 1))
    bpms = 60.0 * fps / lags
    score = ac[lags]
    loc = sorted((k for k in range(1, len(score) - 1) if score[k] >= score[k - 1] and score[k] >= score[k + 1]), key=lambda k: -score[k])
    if not loc:
        return {**base, 'raison': 'aucun pic de periodicite'}
    cands = []
    for k in loc:
        if all(abs(bpms[k] - c['bpm']) / c['bpm'] > 0.06 for c in cands):
            cands.append({'bpm': round(float(bpms[k]), 1), 'score': round(float(score[k]), 3)})
        if len(cands) == 5:
            break
    k0 = loc[0]
    lag = float(lags[k0])
    if 1 <= k0 < len(lags) - 1:                       # affinage sub-echantillon (parabole)
        a, b, c = ac[lags[k0] - 1], ac[lags[k0]], ac[lags[k0] + 1]
        den = a - 2 * b + c
        if den != 0:
            lag += 0.5 * (a - c) / den
    bpm = 60.0 * fps / lag
    conf = float(min(1.0, max(0.0, score[k0])))
    # La decision repose sur le z-score (deja verifie ci-dessus) : la `confiance` (netteté du pic sur une grille discrete)
    # varie de 0.36 a 0.91 pour le meme type de signal selon que la periode tombe ou non sur un multiple du pas d'analyse ;
    # la refuser comme critere evitait de rejeter a tort des morceaux detectes avec z = 13 a 19. Elle reste un indicateur.
    fiable = True
    res = {**base, 'bpm': round(bpm, 1) if fiable else None, 'bpmBrut': round(bpm, 1), 'confiance': round(conf, 3), 'candidats': cands,
           'periodeSec': round(lag / fps, 4), 'fiable': fiable}
    if fiable:
        # La meme pulsation se compte par temps ou par mesure : 62 et 124 BPM sont equivalents. On ne devine pas l'octave, on la liste ;
        # le composeur choisit celle qui se cale sur le tempo cible (cf. choisir_octave). Mesure : le vrai tempo est parmi les 3 premiers
        # candidats dans 12 cas sur 12, mais le premier est a l'octave dans 8 cas sur 12 : trancher serait deviner.
        res['octaves'] = octaves_plausibles(bpm, bpm_min, bpm_max)
    return res
