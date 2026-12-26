# -*- coding: utf-8 -*-
r"""
analyse_fichier.py - ANALYSE TECHNIQUE d'UN fichier audio (generee ou importee). numpy uniquement + ffmpeg pour mp3/flac/ogg/m4a.

Domaine : MESURER. Ne separe pas, ne genere pas, ne mixe pas, ne juge pas la musique. Tout resultat est une MESURE avec une unite,
une methode et une fiabilite ; ce que la mesure ne permet pas de conclure est rendu `null` avec une `raison` (jamais une valeur inventee).

Reutilise sans les copier :
  - mesures_audio   : activite, silences (sans plafond), bandes graves/mediums/aigus
  - sample_tempo    : tempo (helpers de Sample Lab, LECTURE SEULE, importe depuis son dossier ; absent -> tempo null + raison)

Usage : python analyse_fichier.py <fichier_audio> [sortie.json]      (JSON complet sur stdout si pas de sortie)
"""
import os
os.environ.setdefault("OMP_NUM_THREADS", "1")          # limitation des threads BLAS (sur-souscription mesuree : x13 de lenteur)
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
import sys, json, struct, subprocess, shutil, tempfile, time, math
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mesures_audio as M

SCHEMA_VERSION = "1.0"
HELPERS = os.path.dirname(os.path.abspath(__file__))
SR_TEMPO = 22050
FORMATS = (".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aif", ".aiff")
DUREE_MIN_TEMPO_S = 4.0
DUREE_MIN_TONALITE_S = 8.0
NB_POINTS_COURBE = 40
# Tonalite : seuils de DEPART, a valider (voir test_analyse_fichier.py) - ecrits dans le JSON
TONALITE_CORR_MIN = 0.55        # correlation du meilleur profil en dessous : pas de conclusion
TONALITE_ECART_MIN = 0.06       # ecart avec la 2e candidate en dessous : ambigu, pas de conclusion


class ErreurAudio(Exception):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code, self.detail = code, detail


# ======================================================================= DECODAGE
def lire_wav_numpy(chemin):
    """WAV -> (float64 (N, canaux) dans [-1, 1], sr, description du format). PCM 8/16/24/32 et float 32/64, WAVE_FORMAT_EXTENSIBLE."""
    with open(chemin, "rb") as f:
        entete = f.read(12)
        if entete[:4] not in (b"RIFF", b"RIFX") or entete[8:12] != b"WAVE":
            raise ErreurAudio("FORMAT_NON_SUPPORTE", "pas un fichier WAV (RIFF/WAVE absent)")
        if entete[:4] == b"RIFX":
            raise ErreurAudio("FORMAT_NON_SUPPORTE", "WAV big-endian (RIFX) non gere")
        fmt, donnees = None, None
        while True:
            h = f.read(8)
            if len(h) < 8:
                break
            cid, taille = h[:4], struct.unpack("<I", h[4:])[0]
            if cid == b"fmt ":
                b = f.read(taille)
                tag, ch, sr, _, _, bits = struct.unpack("<HHIIHH", b[:16])
                if tag == 0xFFFE and len(b) >= 26:
                    tag = struct.unpack("<H", b[24:26])[0]
                fmt = (tag, ch, sr, bits)
            elif cid == b"data":
                # taille 0 ou 0xFFFFFFFF : fichier en cours d'ecriture ou en flux -> on lit jusqu'a la fin
                restant = os.path.getsize(chemin) - f.tell()
                n = taille if 0 < taille <= restant else restant
                donnees = f.read(n)
                break
            else:
                f.seek(taille + (taille & 1), 1)
    if fmt is None:
        raise ErreurAudio("FORMAT_NON_SUPPORTE", "bloc 'fmt ' absent")
    if donnees is None:
        raise ErreurAudio("AUDIO_ILLISIBLE", "bloc 'data' absent")
    tag, ch, sr, bits = fmt
    if ch < 1 or sr < 1000:
        raise ErreurAudio("AUDIO_ILLISIBLE", "en-tete incoherent (canaux=%d, sr=%d)" % (ch, sr))
    if tag == 1:
        if bits == 8:
            a = (np.frombuffer(donnees, dtype=np.uint8).astype(np.float64) - 128.0) / 128.0
            desc = "PCM 8 bits"
        elif bits == 16:
            a = np.frombuffer(donnees[: len(donnees) // 2 * 2], dtype="<i2").astype(np.float64) / 32768.0
            desc = "PCM 16 bits"
        elif bits == 24:
            n = len(donnees) // 3
            b3 = np.frombuffer(donnees[: n * 3], dtype=np.uint8).reshape(n, 3).astype(np.int32)
            v = b3[:, 0] | (b3[:, 1] << 8) | (b3[:, 2] << 16)
            v = np.where(v & 0x800000, v - 0x1000000, v)
            a = v.astype(np.float64) / 8388608.0
            desc = "PCM 24 bits"
        elif bits == 32:
            a = np.frombuffer(donnees[: len(donnees) // 4 * 4], dtype="<i4").astype(np.float64) / 2147483648.0
            desc = "PCM 32 bits"
        else:
            raise ErreurAudio("FORMAT_NON_SUPPORTE", "PCM %d bits non gere" % bits)
    elif tag == 3:
        if bits == 32:
            a = np.frombuffer(donnees[: len(donnees) // 4 * 4], dtype="<f4").astype(np.float64)
        elif bits == 64:
            a = np.frombuffer(donnees[: len(donnees) // 8 * 8], dtype="<f8").astype(np.float64)
        else:
            raise ErreurAudio("FORMAT_NON_SUPPORTE", "float %d bits non gere" % bits)
        desc = "float %d bits" % bits
    else:
        raise ErreurAudio("FORMAT_NON_SUPPORTE", "codec WAV non gere (tag %d)" % tag)
    n = len(a) // ch
    if n == 0:
        raise ErreurAudio("AUDIO_ILLISIBLE", "aucun echantillon audio")
    return a[: n * ch].reshape(n, ch), sr, desc


def decoder(chemin):
    """Retourne (signal (N, canaux) float64, sr, info_format). WAV : decodeur numpy. Autres formats : ffmpeg -> WAV float temporaire."""
    ext = os.path.splitext(chemin)[1].lower()
    if ext not in FORMATS:
        raise ErreurAudio("FORMAT_NON_SUPPORTE", "extension %s (acceptes : %s)" % (ext, ", ".join(FORMATS)))
    if ext == ".wav":
        a, sr, desc = lire_wav_numpy(chemin)
        return a, sr, {"conteneur": "wav", "codage": desc, "decodeur": "numpy"}
    exe = shutil.which("ffmpeg")
    if not exe:
        raise ErreurAudio("DECODEUR_ABSENT", "ffmpeg introuvable : impossible de lire %s (formats WAV : decodeur integre)" % ext)
    tmp = tempfile.mkdtemp(prefix="analyse_")
    try:
        sortie = os.path.join(tmp, "x.wav")
        r = subprocess.run([exe, "-v", "error", "-i", chemin, "-vn", "-c:a", "pcm_f32le", "-y", sortie], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=300, creationflags=0x08000000)
        if r.returncode != 0 or not os.path.isfile(sortie):
            raise ErreurAudio("AUDIO_ILLISIBLE", "ffmpeg n'a pas pu decoder : %s" % (r.stderr or "").strip()[-300:])
        a, sr, _ = lire_wav_numpy(sortie)
        return a, sr, {"conteneur": ext[1:], "codage": "decode par ffmpeg", "decodeur": "ffmpeg"}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ======================================================================= MESURES
def db(x, plancher=1e-10):
    return 20.0 * math.log10(max(float(x), plancher))


def niveau_et_dynamique(a, sr):
    """Niveau (dBFS), crete, facteur de crete, plage dynamique sur le RMS court. Valeurs en dB, sauf mention."""
    x = M.vers_mono(a)
    pic = float(np.max(np.abs(a)))
    rms = float(np.sqrt(np.mean(x * x)))
    rf, _ = M.rms_fenetres(x, sr, 0.4)          # fenetres de 400 ms (echelle de la perception du niveau)
    r = {"pic_dbfs": round(db(pic), 2), "rms_dbfs": round(db(rms), 2),
         "facteur_de_crete_db": round(db(pic) - db(rms), 2) if rms > 0 else None,
         "ecretage": {"echantillons_au_plafond": int(np.sum(np.abs(a) >= 0.999)), "part": round(float(np.mean(np.abs(a) >= 0.999)), 6)}}
    if rf.size >= 5:
        rf_db = np.array([db(v) for v in rf])
        actifs = rf_db[rf_db > -60.0]                          # on ignore le quasi-silence numerique
        if actifs.size >= 5:
            p10, p95 = np.percentile(actifs, [10, 95])
            r["plage_dynamique_db"] = {"valeur": round(float(p95 - p10), 2), "methode": "percentile 95 - percentile 10 du RMS en fenetres de 400 ms (hors < -60 dBFS)",
                                       "fenetres": int(actifs.size)}
        else:
            r["plage_dynamique_db"] = {"valeur": None, "raison": "moins de 5 fenetres actives"}
    else:
        r["plage_dynamique_db"] = {"valeur": None, "raison": "signal trop court (< 2 s)"}
    r["composante_continue"] = round(float(np.mean(x)), 6)
    return r


def stereo(a):
    """Largeur et correlation. Mono -> null + raison."""
    if a.shape[1] < 2:
        return {"canaux": 1, "correlation_lr": None, "raison": "fichier mono"}
    L, R = a[:, 0], a[:, 1]
    if L.std() < 1e-12 or R.std() < 1e-12:
        return {"canaux": a.shape[1], "correlation_lr": None, "raison": "un canal est silencieux ou constant"}
    corr = float(np.corrcoef(L, R)[0, 1])
    mid, side = (L + R) / 2, (L - R) / 2
    rm, rs = float(np.sqrt(np.mean(mid ** 2))), float(np.sqrt(np.mean(side ** 2)))
    r = {"canaux": a.shape[1], "correlation_lr": round(corr, 4), "niveau_mid_dbfs": round(db(rm), 2), "niveau_side_dbfs": round(db(rs), 2),
         "side_moins_mid_db": round(db(rs) - db(rm), 2)}
    r["interpretation_technique"] = "quasi mono" if corr > 0.98 else ("large" if corr < 0.5 else "stereo normal")
    if corr < -0.2:
        r["alerte"] = "correlation negative : risque d'annulation de phase en mono"
    return r


def courbe_energie(x, sr, n_points=NB_POINTS_COURBE):
    """Courbe d'energie dans le temps : n_points valeurs de RMS (dBFS), plus un resume de l'evolution."""
    duree = len(x) / sr
    n = len(x) // n_points
    if n < int(0.05 * sr):
        return {"points": [], "raison": "signal trop court pour %d points" % n_points}
    blocs = x[: n * n_points].reshape(n_points, n)
    rms = np.sqrt((blocs ** 2).mean(axis=1))
    vals = np.array([db(v) for v in rms])
    t = (np.arange(n_points) + 0.5) * duree / n_points
    pts = [{"t_s": round(float(a), 2), "rms_dbfs": round(float(b), 2)} for a, b in zip(t, vals)]
    tiers = max(1, n_points // 3)
    d, m, f = float(vals[:tiers].mean()), float(vals[tiers:2 * tiers].mean()), float(vals[2 * tiers:].mean())
    pente = float(np.polyfit(t, vals, 1)[0]) if n_points > 2 else 0.0
    return {"points": pts, "unite": "dBFS (RMS par bloc de %.2f s)" % (duree / n_points),
            "debut_moyen_dbfs": round(d, 2), "milieu_moyen_dbfs": round(m, 2), "fin_moyenne_dbfs": round(f, 2),
            "tendance_db_par_minute": round(pente * 60.0, 2),
            "point_le_plus_fort": pts[int(np.argmax(vals))], "point_le_plus_faible": pts[int(np.argmin(vals))],
            "variation_db": round(float(vals.max() - vals.min()), 2)}


def spectre(x, sr):
    """Repartition spectrale : 3 bandes (convention de l'analyste), 7 bandes plus fines, centroide, rolloff, platitude."""
    n = 8192
    nb = max(1, (len(x) - n) // (n // 2) + 1)
    fen = np.hanning(n)
    fr = np.fft.rfftfreq(n, 1.0 / sr)
    pas = max(1, nb // 400)                                    # au plus ~400 fenetres : cout borne quelle que soit la duree
    puiss = np.zeros(len(fr))
    cent, flat, vus = [], [], 0
    for i in range(0, nb, pas):
        seg = x[i * (n // 2): i * (n // 2) + n]
        if len(seg) < n:
            break
        p = np.abs(np.fft.rfft(seg * fen)) ** 2
        puiss += p
        s = p.sum()
        if s > 1e-14:
            cent.append(float((fr * p).sum() / s))
            flat.append(float(np.exp(np.mean(np.log(p[1:] + 1e-20))) / (np.mean(p[1:]) + 1e-20)))
        vus += 1
    if vus == 0 or puiss.sum() <= 0:
        return {"raison": "signal trop court ou silencieux pour le spectre"}
    tot = puiss.sum()
    bords = [(20, 60, "sub"), (60, 250, "basses"), (250, 500, "bas-mediums"), (500, 2000, "mediums"), (2000, 4000, "haut-mediums"),
             (4000, 8000, "presence"), (8000, sr / 2, "aigus")]
    bandes = {nom: round(float(puiss[(fr >= a) & (fr < b)].sum() / tot), 4) for a, b, nom in bords}
    cumul = np.cumsum(puiss) / tot
    rolloff = float(fr[int(np.searchsorted(cumul, 0.85))])
    r = {"bandes_3": M.energie_par_bandes(x, sr), "bandes_fines": bandes,
         "bandes_fines_hz": {nom: [a, round(b)] for a, b, nom in bords},
         "centroide_hz": {"valeur": round(float(np.median(cent)), 1) if cent else None, "methode": "mediane du centroide spectral sur %d fenetres de 8192 points" % len(cent)},
         "rolloff_85_hz": round(rolloff, 1),
         "platitude_spectrale": {"valeur": round(float(np.median(flat)), 4) if flat else None, "echelle": "0 = tonal ... 1 = bruit blanc"},
         "frequence_max_utile_hz": round(float(fr[np.where(puiss > tot * 1e-9)[0].max()]), 0) if np.any(puiss > tot * 1e-9) else None}
    if sr < 32000:
        r["alerte"] = "frequence d'echantillonnage basse (%d Hz) : spectre limite a %.0f Hz" % (sr, sr / 2)
    return r


def silences_et_transitions(x, sr):
    """Silences (M.activite_et_silences, sans plafond) + transitions : variations brusques d'energie entre blocs de 1 s."""
    base = M.activite_et_silences(x, sr)
    res = {k: base[k] for k in ("taux_activite", "nb_silences", "duree_silences_s", "silences", "seuil_rms", "duree_s")}
    res["convention"] = "silence = >= %.1f s sous max(%.0f %% du pic RMS court, -60 dBFS)" % (M.SILENCE_MIN_S, 100 * M.SEUIL_RELATIF)
    res["silence_en_debut_s"] = base["silences"][0][1] if base["silences"] and base["silences"][0][0] <= 0.05 else 0.0
    fin = base["silences"][-1] if base["silences"] else None
    res["silence_en_fin_s"] = round(base["duree_s"] - fin[0], 2) if fin and abs(fin[1] - base["duree_s"]) <= 0.1 else 0.0
    n = int(sr)
    nb = len(x) // n
    trans = []
    if nb >= 4:
        e = np.array([max(db(np.sqrt(np.mean(x[i * n:(i + 1) * n] ** 2))), -80.0) for i in range(nb)])   # sous -80 dBFS : silence, peu importe sa profondeur
        d = np.diff(e)
        # seuil absolu de 6 dB, releve si le morceau fluctue beaucoup en continu : on mesure cette fluctuation par la MEDIANE des
        # variations (robuste : les transitions extremes qu'on cherche n'ecrasent pas le seuil, contrairement a un ecart-type)
        seuil = max(6.0, 3.0 * float(np.median(np.abs(d))))
        for i, v in enumerate(d):
            if abs(v) >= seuil and max(e[i], e[i + 1]) > -50:
                trans.append({"t_s": float(i + 1), "variation_db": round(float(v), 1), "sens": "montee" if v > 0 else "chute"})
        res["transitions"] = {"liste": trans[:50], "nb": len(trans), "seuil_db": round(float(seuil), 1),
                              "methode": "variation du RMS (plancher -80 dBFS) entre secondes consecutives >= max(6 dB, 3 x mediane des variations absolues)"}
    else:
        res["transitions"] = {"liste": [], "nb": 0, "raison": "moins de 4 s : non evaluable"}
    return res


# --- tonalite : profils de Krumhansl-Schmuckler sur un chromagramme (numpy) ---
PROFIL_MAJ = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
PROFIL_MIN = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
NOTES = ["Do", "Do#", "Re", "Re#", "Mi", "Fa", "Fa#", "Sol", "Sol#", "La", "La#", "Si"]
NOTES_EN = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def chromagramme(x, sr):
    """Energie par classe de hauteur (12), 65 Hz - 2 kHz, FFT de 16384 points, au plus ~300 fenetres, pondere par l'energie."""
    n = 16384
    nb = (len(x) - n) // (n // 2) + 1
    if nb < 2:
        return None
    pas = max(1, nb // 300)
    fr = np.fft.rfftfreq(n, 1.0 / sr)
    sel = (fr >= 65.0) & (fr <= 2000.0)
    classes = (np.round(12 * np.log2(fr[sel] / 440.0)).astype(int) + 9) % 12          # La=440 Hz -> classe 9
    chroma = np.zeros(12)
    fen = np.hanning(n)
    for i in range(0, nb, pas):
        seg = x[i * (n // 2): i * (n // 2) + n]
        if len(seg) < n:
            break
        mag = np.abs(np.fft.rfft(seg * fen))[sel]
        chroma += np.bincount(classes, weights=mag, minlength=12)
    s = chroma.sum()
    return chroma / s if s > 0 else None


def tonalite(x, sr):
    duree = len(x) / sr
    base = {"methode": "profils de Krumhansl-Schmuckler sur chromagramme (65-2000 Hz)", "unite_confiance": "correlation de Pearson (-1..1)",
            "seuils": {"correlation_min": TONALITE_CORR_MIN, "ecart_2e_candidate_min": TONALITE_ECART_MIN}}
    if duree < DUREE_MIN_TONALITE_S:
        return dict(base, tonalite=None, fiabilite="indeterminee", raison="signal trop court (%.1f s < %.0f s)" % (duree, DUREE_MIN_TONALITE_S))
    ch = chromagramme(x, sr)
    if ch is None:
        return dict(base, tonalite=None, fiabilite="indeterminee", raison="chromagramme non calculable (signal silencieux)")
    plat = float(np.std(ch) / (np.mean(ch) + 1e-12))
    if plat < 0.12:
        return dict(base, tonalite=None, fiabilite="indeterminee", raison="chromagramme quasi plat (contenu non tonal : bruit, percussions)", platitude_chroma=round(plat, 3))
    cands = []
    for mode, profil in (("majeur", PROFIL_MAJ), ("mineur", PROFIL_MIN)):
        for k in range(12):
            c = float(np.corrcoef(ch, np.roll(profil, k))[0, 1])
            cands.append((c, k, mode))
    cands.sort(reverse=True)
    (c1, k1, m1), (c2, k2, m2) = cands[0], cands[1]
    ecart = c1 - c2
    top = [{"tonalite": "%s %s" % (NOTES[k], m), "tonique_en": NOTES_EN[k], "mode": m, "correlation": round(c, 4)} for c, k, m in cands[:3]]
    # relatif majeur/mineur : meme notes, confusion frequente (distance 3 demi-tons) -> signale
    relatif = (m1 != m2) and ((k1 - k2) % 12 in (3, 9))
    res = dict(base, candidates=top, ecart_avec_2e=round(ecart, 4), chroma=[round(float(v), 4) for v in ch], notes_chroma=NOTES_EN, platitude_chroma=round(plat, 3))
    if c1 < TONALITE_CORR_MIN:
        return dict(res, tonalite=None, fiabilite="indeterminee", raison="correlation %.2f < %.2f : aucun profil ne correspond nettement" % (c1, TONALITE_CORR_MIN))
    if ecart < TONALITE_ECART_MIN:
        return dict(res, tonalite=None, fiabilite="indeterminee", raison="ecart avec la 2e candidate %.3f < %.2f : ambigu%s" % (
            ecart, TONALITE_ECART_MIN, " (relatif majeur/mineur ?)" if relatif else ""))
    fiab = "elevee" if (c1 >= 0.75 and ecart >= 0.12) else "moyenne"
    out = dict(res, tonalite="%s %s" % (NOTES[k1], m1), tonique_en=NOTES_EN[k1], mode=m1, correlation=round(c1, 4), fiabilite=fiab)
    if relatif:
        out["avertissement"] = "la 2e candidate est le relatif %s : confusion majeur/mineur possible" % m2
    return out


# --- tempo : sample_tempo (Sample Lab) en lecture seule ---
def reechantillonner(x, sr_src, sr_dst):
    if sr_src == sr_dst:
        return x
    n = int(len(x) * sr_dst / sr_src)
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x)


def tempo(x, sr):
    if len(x) / sr < DUREE_MIN_TEMPO_S:
        return {"bpm": None, "fiabilite": "indeterminee", "raison": "signal trop court (< %.0f s)" % DUREE_MIN_TEMPO_S}
    try:
        if HELPERS not in sys.path:
            sys.path.insert(0, HELPERS)
        import sample_tempo as ST
    except Exception as e:
        return {"bpm": None, "fiabilite": "indeterminee", "raison": "module de tempo indisponible : %s" % e}
    try:
        t = ST.analyser_tempo(reechantillonner(x, sr, SR_TEMPO).astype(np.float32), SR_TEMPO)
    except Exception as e:
        return {"bpm": None, "fiabilite": "indeterminee", "raison": "calcul du tempo en echec : %s" % e}
    z = float(t.get("zScore", 0.0) or 0.0)
    res = {"bpm": t.get("bpm"), "octaves_possibles": t.get("octaves"), "candidats": t.get("candidats"), "z_score": round(z, 1), "periode_s": t.get("periodeSec"),
           "unite": "battements par minute",
           "note": "un tempo se mesure a une octave pres (x2, /2) : le choix de l'octave appartient au musicien ; z-score = force statistique de la pulsation"}
    if t.get("bpm") is None:
        return dict(res, fiabilite="indeterminee", raison=t.get("raison", "aucune pulsation reguliere distinguable du hasard"))
    res["fiabilite"] = "elevee" if z >= 30 else ("moyenne" if z >= 15 else "faible")
    res["echelle_fiabilite"] = "z >= 30 elevee ; 15 <= z < 30 moyenne ; 8 <= z < 15 faible (en dessous : indeterminee)"
    return res


# ======================================================================= ORCHESTRATION
def analyser_fichier(chemin):
    t0 = time.time()
    res = {"schema_version": SCHEMA_VERSION, "fichier": os.path.abspath(chemin), "ok": True, "erreurs": [], "avertissements": []}
    if not os.path.isfile(chemin):
        raise ErreurAudio("FICHIER_INTROUVABLE", chemin)
    a, sr, info = decoder(chemin)
    x = M.vers_mono(a)
    duree = len(x) / sr
    res["fichier_info"] = dict(info, taille_octets=os.path.getsize(chemin), sample_rate_hz=sr, canaux=int(a.shape[1]), echantillons=int(len(x)))
    res["duree"] = {"secondes": round(duree, 3), "unite": "s", "methode": "nombre d'echantillons / frequence d'echantillonnage (decodage complet)"}
    if not np.all(np.isfinite(a)):
        res["avertissements"].append("valeurs non finies (NaN/Inf) dans le signal : remplacees par 0 pour les mesures")
        a = np.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0)
        x = M.vers_mono(a)
    if float(np.max(np.abs(a))) < 1e-9:
        res["avertissements"].append("signal numeriquement silencieux : la plupart des mesures sont sans objet")
    if np.max(np.abs(a)) > 1.0 + 1e-6:
        res["avertissements"].append("valeurs au-dela de 0 dBFS (%.2f) : fichier float depassant la pleine echelle" % float(np.max(np.abs(a))))
    if duree < 1.0:
        res["avertissements"].append("moins de 1 s : mesures peu significatives")
    for nom, f in (("niveau", lambda: niveau_et_dynamique(a, sr)), ("stereo", lambda: stereo(a)), ("energie", lambda: courbe_energie(x, sr)),
                   ("spectre", lambda: spectre(x, sr)), ("silences", lambda: silences_et_transitions(x, sr)),
                   ("tonalite", lambda: tonalite(x, sr)), ("tempo", lambda: tempo(x, sr))):
        try:
            res[nom] = f()
        except Exception as e:                                  # une mesure en echec n'empeche pas les autres : elle est signalee
            res[nom] = None
            res["erreurs"].append({"mesure": nom, "code": "MESURE_EN_ECHEC", "detail": "%s: %s" % (type(e).__name__, str(e)[:200])})
    if res["erreurs"]:
        res["ok"] = False
    res["resume"] = resume(res)
    res["duree_analyse_s"] = round(time.time() - t0, 2)
    res["limites"] = ["Mesures techniques : elles ne disent rien de la qualite artistique.",
                      "Un tempo est donne a une octave pres ; une tonalite n'est donnee que si elle est nettement separee de la 2e candidate.",
                      "Les seuils (silence, activite, tonalite, fiabilite) sont des valeurs de depart ecrites dans le JSON, non calibrees sur un large corpus."]
    return res


def resume(r):
    """Resume LISIBLE, uniquement construit a partir des mesures ci-dessus (rien d'ajoute)."""
    lig = []
    if r.get("duree"):
        lig.append("duree %.1f s" % r["duree"]["secondes"])
    n = r.get("niveau")
    if n:
        lig.append("pic %.1f dBFS, RMS %.1f dBFS" % (n["pic_dbfs"], n["rms_dbfs"]))
        pd = n.get("plage_dynamique_db", {})
        if pd and pd.get("valeur") is not None:
            lig.append("plage dynamique %.1f dB" % pd["valeur"])
        if n["ecretage"]["echantillons_au_plafond"] > 0:
            lig.append("%d echantillons au plafond (ecretage possible)" % n["ecretage"]["echantillons_au_plafond"])
    t = r.get("tempo")
    if t:
        lig.append("tempo %s BPM (%s)" % (t["bpm"], t["fiabilite"]) if t.get("bpm") is not None else "tempo indetermine")
    k = r.get("tonalite")
    if k:
        lig.append("tonalite %s (%s)" % (k["tonalite"], k["fiabilite"]) if k.get("tonalite") else "tonalite indeterminee")
    s = r.get("silences")
    if s:
        lig.append("%d silence(s), activite %.0f %%" % (s["nb_silences"], 100 * (s["taux_activite"] or 0)))
        if s.get("transitions", {}).get("nb"):
            lig.append("%d transition(s) marquee(s)" % s["transitions"]["nb"])
    e = r.get("energie")
    if e and e.get("tendance_db_par_minute") is not None:
        lig.append("energie : debut %.1f / milieu %.1f / fin %.1f dBFS" % (e["debut_moyen_dbfs"], e["milieu_moyen_dbfs"], e["fin_moyenne_dbfs"]))
    return lig


def main(argv):
    if len(argv) < 2:
        print(json.dumps({"ok": False, "erreur": {"code": "REQUETE_INVALIDE", "detail": "usage : analyse_fichier.py <fichier_audio> [sortie.json]"}}))
        return 1
    try:
        res = analyser_fichier(argv[1])
    except ErreurAudio as e:
        res = {"schema_version": SCHEMA_VERSION, "ok": False, "fichier": argv[1], "erreur": {"code": e.code, "detail": e.detail}}
    except Exception as e:
        import traceback
        res = {"schema_version": SCHEMA_VERSION, "ok": False, "fichier": argv[1], "erreur": {"code": "ERREUR_INTERNE", "detail": traceback.format_exc()[-800:]}}
    txt = json.dumps(res, ensure_ascii=False, indent=1, default=lambda o: float(o) if isinstance(o, (np.floating, np.integer)) else str(o))
    if len(argv) > 2:
        os.makedirs(os.path.dirname(os.path.abspath(argv[2])), exist_ok=True)
        with open(argv[2] + ".tmp", "w", encoding="utf-8") as f:
            f.write(txt)
        os.replace(argv[2] + ".tmp", argv[2])
        print(json.dumps({"ok": res["ok"], "sortie": os.path.abspath(argv[2]), "resume": res.get("resume"), "erreur": res.get("erreur")}, ensure_ascii=False))
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        print(txt)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
