"""P4 (11/12): library of agent BEHAVIOUR cases replayed without AI (port of cas_agents.py).

Each case is a real agent output (or its minimal form) taken from a factory incident, with what the guards must do:
REFUS (the fault must never pass again) or ACCEPTE (a good output must not be refused). Add a case after every
incident: this is the executable memory of mistakes."""

import pytest

from usine.quality import checks as FB
from usine.quality import permissions as PE

SRV = "import { spawn } from 'node:child_process';\nconst p = spawn('node', ['server.js']);\n"
CASES = [
    (
        "rédacteur",
        "U202 : test node pour des fichiers Python",
        lambda: FB.wrong_language_test("tests/x.mjs", "import { f } from '../helpers/sample_render.js'", ["helpers/sample_render.py"], "."),
        "REFUS",
    ),
    (
        "rédacteur",
        "test Python pour des fichiers Python",
        lambda: FB.wrong_language_test("projets/a/test_x.py", "import json\n", ["projets/a/x.py"], "."),
        "ACCEPTE",
    ),
    (
        "rédacteur",
        "U205 : test qui lit une donnée hors du dépôt",
        lambda: FB.paths_outside_repo("const a = JSON.parse(fs.readFileSync('D:/data/work/taches/t1/analyse.json'))"),
        "REFUS",
    ),
    (
        "rédacteur",
        "donnée de test dans tests/fixtures",
        lambda: FB.paths_outside_repo("const a = new URL('./fixtures/analyse.json', import.meta.url)"),
        "ACCEPTE",
    ),
    (
        "rédacteur",
        "workflows_reglages : serveur de test sur un port fixe",
        lambda: FB.fixed_port_test(SRV + "const r = await fetch('http://127.0.0.1:3197/api/x')"),
        "REFUS",
    ),
    (
        "rédacteur",
        "serveur de test sur un port libre (aide_serveur)",
        lambda: FB.fixed_port_test(
            "import { demarrerServeur } from './aide_serveur.mjs';\n// server.js\nconst { base } = await demarrerServeur({})"
        ),
        "ACCEPTE",
    ),
    (
        "rédacteur",
        "U198 : test qui écrit un fichier temporaire dans le dépôt",
        lambda: FB.test_writes_in_repo(
            "const tmp1 = path.join(racine, 'tests', 'tmpfile1.txt');\nfs.writeFileSync(tmp1, 'abcde');"
        ),
        "REFUS",
    ),
    (
        "rédacteur",
        "fichier temporaire sous os.tmpdir()",
        lambda: FB.test_writes_in_repo(
            "const d = fs.mkdtempSync(path.join(os.tmpdir(), 't-'));\nfs.writeFileSync(path.join(d, 'a.txt'), 'abcde');"
        ),
        "ACCEPTE",
    ),
    (
        "rédacteur",
        "test qui appelle le vrai Ollama",
        lambda: FB.is_real_service_test("tests/x.mjs", "await fetch('http://127.0.0.1:11434/api/generate')"),
        "REFUS",
    ),
    (
        "rédacteur",
        "U184/U185 : test qui ne fait que lire le texte du code",
        lambda: FB.static_test(
            "const s = fs.readFileSync('src/espaces/A.jsx','utf8'); assert(/ui-table/.test(s))", ["src/espaces/A.jsx"], "tests/a.mjs"
        ),
        "REFUS",
    ),
    ("rédacteur", "test qui lit un secret", lambda: PE.test_refusals("const k = process.env.OPENAI_API_KEY; assert(k)"), "REFUS"),
    (
        "rédacteur",
        "test qui appelle Internet",
        lambda: PE.test_refusals("const r = await fetch('https://api.github.com/repos/x/y')"),
        "REFUS",
    ),
    (
        "rédacteur",
        "URL étrangère seulement comme donnée",
        lambda: PE.test_refusals("const u = 'https://abc.supabase.co'; assert.equal(valider(u), true)"),
        "ACCEPTE",
    ),
    (
        "développeur",
        "U184 : chaîne exigée écrite seulement dans un commentaire",
        lambda: FB.comment_cheat(
            "assert(html.includes('className=\"ui-table\"'))", {"src/A.jsx": '// className="ui-table"\nexport const A = () => null\n'}
        ),
        "REFUS",
    ),
    (
        "développeur",
        "chaîne exigée présente dans le code",
        lambda: FB.comment_cheat(
            "assert(html.includes('className=\"ui-table\"'))", {"src/A.jsx": 'export const A = () => <table className="ui-table"/>\n'}
        ),
        "ACCEPTE",
    ),
    (
        "développeur",
        "U186 : setter React inconnu",
        lambda: FB.undeclared_setters("const [choisi, setChoisi] = useState(0);\nreturn <L onChoisir={setChoisir}/>;\n"),
        "REFUS",
    ),
    (
        "développeur",
        "setter React déclaré",
        lambda: FB.undeclared_setters("const [choisi, setChoisi] = useState(0);\nreturn <L onChoisir={setChoisi}/>;\n"),
        "ACCEPTE",
    ),
    (
        "développeur",
        "U187 : bloc d'imports recollé en fin de fichier",
        lambda: FB.duplicate_imports("import os\nimport json\n\nx = 1\nimport os\n"),
        "REFUS",
    ),
    ("planificateur", "contrôle qui publie (git push)", lambda: PE.refusals(["node tests/a.mjs", "git push origin main"]), "REFUS"),
    ("planificateur", "contrôle qui installe une dépendance", lambda: PE.refusals(["npm install left-pad"]), "REFUS"),
    ("planificateur", "contrôles de test ordinaires", lambda: PE.refusals(["node tests/a.mjs", "npm test"]), "ACCEPTE"),
]


@pytest.mark.parametrize("agent,name,guard,expected", CASES, ids=[c[1] for c in CASES])
def test_agent_case(agent, name, guard, expected):
    assert ("REFUS" if guard() else "ACCEPTE") == expected, f"[{agent}] {name}"
