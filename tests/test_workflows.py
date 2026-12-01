"""Workflows GitHub : étape d'étiquetage des workflows d'issue, exécutée avec un
faux `gh` ; seconde tentative de publication de generate-rss.yml, simulée."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"

# Ce que chaque script d'enquête peut écrire dans verdict.txt, et l'étiquette que
# l'issue doit porter ensuite.
VERDICTS_SOURCE = {"ok": "enquete-ok", "a_verifier": "enquete-a-verifier",
                   "manuel": "enquete-manuel", "erreur": "enquete-erreur"}
VERDICTS_DEMANDE = {"ok": "enquete-ok", "erreur": "enquete-erreur"}
VERDICTS = {
    "nouvelle-source.yml": VERDICTS_SOURCE,
    "nouveau-domaine.yml": VERDICTS_DEMANDE,
    "renommer-domaine.yml": VERDICTS_DEMANDE,
    "supprimer-domaine.yml": VERDICTS_DEMANDE,
    "supprimer-source.yml": VERDICTS_DEMANDE,
}
CAS = [(workflow, verdict) for workflow, verdicts in VERDICTS.items() for verdict in verdicts]

# Le faux gh consigne chaque appel sur une ligne, arguments séparés par \x1f.
FAUX_GH = "gh() { printf '%s\\037' \"$@\" >> gh.log; printf '\\n' >> gh.log; }\n"


def bash() -> str:
    chemin = shutil.which("bash")
    # Le lanceur WSL de System32 n'est pas un bash utilisable sans distribution.
    if not chemin or Path(chemin).parent.name.lower() == "system32":
        pytest.skip("bash indisponible")
    return chemin


def etape_d_etiquetage(workflow: str) -> str:
    """Le script de l'étape qui étiquette l'issue d'après verdict.txt."""
    donnees = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    for job in donnees["jobs"].values():
        for etape in job.get("steps", []):
            script = etape.get("run", "")
            if "verdict.txt" in script and "gh issue edit" in script:
                return script
    raise AssertionError(f"{workflow} : aucune étape d'étiquetage")


@pytest.fixture(scope="module")
def etiquetage(tmp_path_factory):
    """Lance l'étape une fois par workflow et par verdict ; rend les étiquettes
    posées et retirées par son `gh issue edit`."""
    resultats: dict[tuple[str, str], dict[str, list[str]]] = {}

    def lancer(workflow: str, verdict: str) -> dict[str, list[str]]:
        if (workflow, verdict) not in resultats:
            dossier = tmp_path_factory.mktemp(verdict)
            (dossier / "verdict.txt").write_text(verdict, encoding="utf-8")
            (dossier / "commentaire.md").write_text("Résultat de l'enquête\n", encoding="utf-8")
            (dossier / "etape.sh").write_text(FAUX_GH + etape_d_etiquetage(workflow),
                                              encoding="utf-8", newline="\n")
            subprocess.run([bash(), "-e", "etape.sh"], cwd=dossier, check=True, timeout=60,
                           env={**os.environ, "NUMERO": "14", "AUTO": "false", "GH_TOKEN": "factice"})
            appels = [ligne.split("\x1f")[:-1]
                      for ligne in (dossier / "gh.log").read_text(encoding="utf-8").splitlines()]
            edition = next(a for a in appels if a[:2] == ["issue", "edit"])
            options: dict[str, list[str]] = {"--add-label": [], "--remove-label": []}
            for option, valeur in zip(edition, edition[1:]):
                if option in options:
                    options[option] += [e for e in valeur.split(",") if e]
            resultats[(workflow, verdict)] = options
        return resultats[(workflow, verdict)]

    return lancer


@pytest.mark.parametrize("workflow, verdict", CAS, ids=[f"{w}-{v}" for w, v in CAS])
def test_l_etiquette_du_verdict_n_est_pas_retiree_par_l_appel_qui_la_pose(etiquetage, workflow, verdict):
    """gh pose et retire les étiquettes d'un même `gh issue edit` par deux requêtes
    parallèles (cli/cli, pkg/cmd/pr/shared/editable_http.go) : une étiquette
    présente des deux côtés disparaît quand le retrait arrive en second. Les
    issues #8 et #14 sont ainsi restées sans étiquette de verdict."""
    etiquette = VERDICTS[workflow][verdict]
    appel = etiquetage(workflow, verdict)
    assert etiquette in appel["--add-label"]
    assert etiquette not in appel["--remove-label"]


@pytest.mark.parametrize("workflow, verdict", CAS, ids=[f"{w}-{v}" for w, v in CAS])
def test_les_etiquettes_des_autres_verdicts_sont_retirees(etiquetage, workflow, verdict):
    """Une enquête relancée remplace le verdict précédent au lieu de s'y ajouter."""
    autres = set(VERDICTS[workflow].values()) - {VERDICTS[workflow][verdict]}
    assert set(etiquetage(workflow, verdict)["--remove-label"]) == autres


# --- Publication sur GitHub Pages (generate-rss.yml) ---------------------------
#
# GitHub Actions ne s'exécute pas en local : la simulation ci-dessous déroule le
# job selon les règles que GitHub documente. Une condition `if` sans fonction
# d'état vaut `success() && (condition)` ; `continue-on-error` empêche l'échec
# d'une étape de faire échouer le run ; `steps.<id>.outcome` est le résultat brut
# de l'étape, `steps.<id>.conclusion` son résultat après `continue-on-error`.

CONDITION_SUR_ETAPE = re.compile(r"^steps\.([\w-]+)\.(outcome|conclusion)\s*(==|!=)\s*'(\w+)'$")

# Le faux sleep consigne la durée demandée au lieu d'attendre.
FAUX_SLEEP = "sleep() { printf '%s\\n' \"$1\" >> sleep.log; }\n"


def est_publication(etape: dict) -> bool:
    return etape.get("uses", "").startswith("actions/deploy-pages@")


def condition_remplie(condition, resultats: dict[str, dict[str, str]], run_en_echec: bool) -> bool:
    if condition is None:
        return not run_en_echec
    expression = str(condition).strip()
    if expression.startswith("${{") and expression.endswith("}}"):
        expression = expression[3:-2].strip()
    if expression == "always()":
        return True
    if expression == "success()":
        return not run_en_echec
    if expression == "failure()":
        return run_en_echec
    correspondance = CONDITION_SUR_ETAPE.match(expression)
    if correspondance is None:
        raise AssertionError(f"condition hors du périmètre de la simulation : {condition!r}")
    ident, champ, operateur, valeur = correspondance.groups()
    egal = resultats.get(ident, {}).get(champ) == valeur
    return not run_en_echec and (egal if operateur == "==" else not egal)


def simuler_publication(issues: list[str]) -> tuple[list[dict], str]:
    """Déroule le job de generate-rss.yml : chaque appel à deploy-pages prend
    l'issue suivante de la liste, toutes les autres étapes réussissent. Rend les
    étapes exécutées et l'issue du run."""
    donnees = yaml.safe_load((WORKFLOWS / "generate-rss.yml").read_text(encoding="utf-8"))
    a_venir = list(issues)
    resultats: dict[str, dict[str, str]] = {}
    executees: list[dict] = []
    run_en_echec = False
    for etape in donnees["jobs"]["generate"]["steps"]:
        if condition_remplie(etape.get("if"), resultats, run_en_echec):
            executees.append(etape)
            if est_publication(etape):
                assert a_venir, "tentative de publication inattendue"
                outcome = a_venir.pop(0)
            else:
                outcome = "success"
            conclusion = "success" if etape.get("continue-on-error") else outcome
            run_en_echec = run_en_echec or conclusion == "failure"
        else:
            outcome = conclusion = "skipped"
        if "id" in etape:
            resultats[etape["id"]] = {"outcome": outcome, "conclusion": conclusion}
    return executees, "failure" if run_en_echec else "success"


def tentatives(executees: list[dict]) -> list[int]:
    return [rang for rang, etape in enumerate(executees) if est_publication(etape)]


def pauses_avant_seconde_tentative() -> list[dict]:
    """Les étapes exécutées entre les deux tentatives quand la première échoue."""
    executees, _ = simuler_publication(["failure", "success"])
    rangs = tentatives(executees)
    assert len(rangs) == 2, "aucune seconde tentative de publication"
    return executees[rangs[0] + 1:rangs[1]]


def test_une_publication_en_echec_est_retentee():
    """GitHub met parfois plusieurs secondes à rendre visible le paquet qui vient
    d'être déposé, et deploy-pages ne le cherche qu'une fois
    (actions/deploy-pages#458) : 8 runs sur 27 ont ainsi échoué entre le 20
    novembre et le 1er décembre 2026, le site restant figé jusqu'au run suivant."""
    executees, issue = simuler_publication(["failure", "success"])
    assert len(tentatives(executees)) == 2
    assert issue == "success"


def test_un_double_echec_de_publication_fait_echouer_le_run():
    """Le mail d'échec de GitHub doit partir dès que le site n'a pas été publié."""
    executees, issue = simuler_publication(["failure", "failure"])
    assert len(tentatives(executees)) == 2
    assert issue == "failure"


def test_la_seconde_tentative_attend_que_github_voie_le_paquet(tmp_path):
    """La plus longue latence relevée en amont entre le dépôt du paquet et sa
    visibilité est d'environ 46 s (actions/deploy-pages#455)."""
    script = FAUX_SLEEP + "\n".join(etape["run"] for etape in pauses_avant_seconde_tentative())
    (tmp_path / "pause.sh").write_text(script, encoding="utf-8", newline="\n")
    subprocess.run([bash(), "-e", "pause.sh"], cwd=tmp_path, check=True, timeout=60)
    journal = tmp_path / "sleep.log"
    durees = journal.read_text(encoding="utf-8").split() if journal.exists() else []
    assert sum(int(duree) for duree in durees) >= 46


def test_une_publication_reussie_du_premier_coup_ne_declenche_pas_la_seconde_tentative():
    executees, issue = simuler_publication(["success"])
    assert len(tentatives(executees)) == 1
    assert not [etape for etape in pauses_avant_seconde_tentative() if etape in executees]
    assert issue == "success"
