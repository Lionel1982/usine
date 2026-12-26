"""Rules added by the evening supervision of 14/12. The cases are the real ones of the day (R36, U252)."""

from usine.quality import checks as C

R36 = """diff --git a/regnes-deck/src/engine.js b/regnes-deck/src/engine.js
--- a/regnes-deck/src/engine.js
+++ b/regnes-deck/src/engine.js
@@ -852,8 +865,8 @@
 export function applyAction(state, action) {
   if (state.phase !== 'playing') throw new IllegalAction('La partie est terminée.');
-  if (action.player !== state.current) throw new IllegalAction("Ce n'est pas votre tour.");
-  const s = structuredClone(state);
+  const s = state;
+  s.current = action.player;
   s.fx = [];
"""

U252_DIFF = """--- a/src/espaces/OngletVersions3d.jsx
+++ b/src/espaces/OngletVersions3d.jsx
@@ -33,6 +39,7 @@
       </div>
+      <div>Visionneuse3D</div>
     </>
"""
U252_FILE = "import { Etat } from '../ui/composants.js';\nimport Visionneuse3D from '../Visionneuse3D.jsx';\n"
U252_TEST = """import { importerJsx, rendre } from './outils_jsx.mjs';
const { VueVersions3d } = await importerJsx('src/espaces/OngletVersions3d.jsx');
const html = await rendre(VueVersions3d, { donnees: { versions: [] } });
if (!html.includes('Visionneuse3D')) ko.push('Composant Visionneuse3D non importé');
"""


def test_removed_guards_of_r36():
    g = C.removed_guards(R36, "Ajouter les sons dans fx().")
    assert len(g) == 2 and "pas votre tour" in g[0] and "structuredClone" in g[1]
    # the spec asks for it: left alone
    assert C.removed_guards(R36, "Retirer structuredClone et le refus « Ce n'est pas votre tour. »") == []
    # in a test file: not a guard of the product
    assert C.removed_guards(R36, "", lambda p: True) == []


def test_a_moved_or_reworded_guard_is_kept():
    d = "--- a/x.js\n+++ b/x.js\n@@ -1,2 +1,2 @@\n-  if (!r.ok) throw new Error('refusé');\n+  if (!r.ok) throw new Error(`le serveur a répondu ${r.status}`);\n"
    assert C.removed_guards(d) == []


def test_component_name_written_as_text():
    assert len(C.component_as_text(U252_DIFF, lambda p: U252_FILE)) == 1
    assert C.component_as_text(U252_DIFF, lambda p: "") == []  # an ordinary word, not an imported component
    ok = U252_DIFF.replace("<div>Visionneuse3D</div>", "<Visionneuse3D src={glb} />")
    assert C.component_as_text(ok, lambda p: U252_FILE) == []


def test_a_test_cannot_look_for_a_component_name():
    assert "NOM d'un composant" in C.component_name_in_html(U252_TEST, {"Visionneuse3D"})
    assert C.component_name_in_html(U252_TEST.replace("'Visionneuse3D'", "'vis3d-fond'"), {"Visionneuse3D"}) == ""
    assert C.component_name_in_html(U252_TEST, {"Backlog"}) == ""


def test_folder_suite_holds_every_delivered_test(tmp_path):
    d = tmp_path / "regnes-deck" / "tests"
    d.mkdir(parents=True)
    for n in ("_outils_test.mjs", "t18_jeu_partie.mjs", "e131_inc2.mjs", "e131_inc3.mjs", "notes.md"):
        (d / n).write_text("", encoding="utf-8")
    L = [
        {"id": "R36", "statut": "fait", "controles": ["node regnes-deck/tests/e131_inc2.mjs"]},
        {"id": "R37", "statut": "bloque", "controles": ["node regnes-deck/tests/e131_inc3.mjs"]},
    ]
    got = C.folder_tests(L, ["regnes-deck/tests"], str(tmp_path), "R40")
    assert got == ["node regnes-deck/tests/e131_inc2.mjs", "node regnes-deck/tests/t18_jeu_partie.mjs"]
    assert C.folder_tests(L, ["absent"], str(tmp_path)) == []


def test_fictitious_item_shown_on_screen():
    d = """+++ b/src/espaces/OngletFigurines.jsx
@@ -0,0 +1,2 @@
+  // si aucune figurine n’est encore chargée, on affiche la figurine fictive
+  const L = figurines.length ? figurines : [{ id: 'dummy', vignette: '/dummy.png' }];
"""
    assert len(C.simulated_result(d)) == 2  # U250
    assert C.simulated_result("+++ b/a.js\n@@ -0,0 +1 @@\n+// état réel d'implémentation (aucune commande factice).\n") == []
