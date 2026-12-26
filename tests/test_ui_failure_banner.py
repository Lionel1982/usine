"""The ticket page must not announce an outcome while the factory is still advancing.

23/12 (Combat Épique): the plan view showed « DIAGNOSTIC DE L'ÉCHEC — Pourquoi c'est arrêté » because old
failed delivery tasks remained in the live plan, while `media.video` was still running and producing shots.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "src" / "usine" / "static"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is needed to execute the dashboard helper")
def test_failure_diagnosis_only_when_the_ticket_is_really_stopped(tmp_path):
    src = (STATIC / "app.js").read_text(encoding="utf-8")
    start = src.index("function failureReasonShort")
    end = src.index("// The story of the ticket", start)
    helpers = src[start:end]
    script = (
        "const esc=(s)=>String(s??''); const fr=(s)=>String(s??''); const titreFr=(x)=>x;\n"
        "const when=()=>''; const dur=()=>''; const hashOf=()=>'#';\n"
        + helpers
        + """
const T=(id,status)=>({id,title:id,capability:'media.image',status,status_reason:'',attempts:1,max_attempts:3,updated_at:'2026-12-23T10:00:00Z'});
const show=(ticketStatus,tasks)=>failureDiagnosis({ticket:{id:'tkt_x',status:ticketStatus,title:'X'}},tasks,{},null)!=='';
console.log(JSON.stringify({
  active_running_with_old_failure: show('active',[T('video','running'),T('delivery','failed')]),
  active_ready_after_failure: show('active',[T('image','ready'),T('delivery','failed')]),
  active_pending_after_failure: show('active',[T('image','pending'),T('delivery','failed')]),
  active_stuck: show('active',[T('video','failed'),T('delivery','blocked')]),
  failed_ticket: show('failed',[T('video','failed')]),
  done_with_old_failure: show('done',[T('delivery','failed')]),
  paused_with_old_failure: show('paused',[T('delivery','failed')]),
}));
"""
    )
    path = tmp_path / "failure-banner.cjs"
    path.write_text(script, encoding="utf-8")
    out = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=30, check=True)
    seen = json.loads(out.stdout.strip().splitlines()[-1])
    assert seen == {
        "active_running_with_old_failure": False,
        "active_ready_after_failure": False,
        "active_pending_after_failure": False,
        "active_stuck": True,
        "failed_ticket": True,
        "done_with_old_failure": False,
        "paused_with_old_failure": False,
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="node is needed to execute the dashboard helper")
def test_the_overview_hero_names_the_external_job(tmp_path):
    src = (STATIC / "app.js").read_text(encoding="utf-8")
    start = src.index("function cockpitHero(o, d) {")
    end = src.index("async function overview(", start)
    script = (
        "const esc=(s)=>String(s??'');\n"
        + src[start:end]
        + """
const busy = cockpitHero({running: [], code_stopped: false, gpu: {media: {externe: true, titre: "Essai du contrôle visuel", etape: "plan 1 : animation"}}}, null);
const idle = cockpitHero({running: [], code_stopped: false, gpu: {media: null}}, null);
console.log(JSON.stringify({busy, idle}));
"""
    )
    path = tmp_path / "external-hero.cjs"
    path.write_text(script, encoding="utf-8")
    out = subprocess.run(["node", str(path)], capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    seen = json.loads(out.stdout.strip().splitlines()[-1])
    assert "Essai du contrôle visuel" in seen["busy"] and "programme extérieur" in seen["busy"]
    assert "Rien sur la carte pour l'instant" not in seen["busy"]
    assert "Rien sur la carte pour l'instant" in seen["idle"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is needed to execute the dashboard helper")
def test_delivery_advice_distinguishes_rejected_inspection_from_missing_inspection(tmp_path):
    src = (STATIC / "app.js").read_text(encoding="utf-8")
    start = src.index("const REASON_FR")
    end = src.index("function groupTriageItems", start)
    script = (
        "const fr=(s)=>String(s??'');\n" + src[start:end] + "\n"
        "const msg=(state)=>'delivery blocked: relevant artifacts lack an accepted quality control: result/image_1.png=' + state;\n"
        "console.log(JSON.stringify({inspected: reasonFr(msg('inspected')), uninspected: reasonFr(msg('uninspected'))}));\n"
    )
    path = tmp_path / "delivery-advice.cjs"
    path.write_text(script, encoding="utf-8")
    out = subprocess.run(["node", str(path)], capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    seen = json.loads(out.stdout.strip().splitlines()[-1])
    assert "déjà effectué mais non accepté" in seen["inspected"]
    assert "Lancer l'inspection" in seen["uninspected"]
