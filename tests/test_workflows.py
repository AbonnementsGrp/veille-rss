"""Workflows GitHub : étape d'étiquetage des workflows d'issue, exécutée avec un
faux `gh` ; seconde tentative de publication de generate-rss.yml, simulée ;
enregistrement des flux générés, rejoué sur un vrai dépôt git."""

from __future__ import annotations

import json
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


# --- Enregistrement des flux générés (generate-rss.yml) ------------------------
#
# Les générations passent l'une après l'autre (groupe `concurrency`), mais le
# commit dont chacune repart dépend du checkout. La scène est rejouée sur un vrai
# dépôt git, avec le script réel de l'étape d'enregistrement.


def etape_d_enregistrement() -> str:
    """Le script de l'étape qui enregistre les flux générés dans le dépôt."""
    donnees = yaml.safe_load((WORKFLOWS / "generate-rss.yml").read_text(encoding="utf-8"))
    for etape in donnees["jobs"]["generate"]["steps"]:
        if "git push" in etape.get("run", ""):
            return etape["run"]
    raise AssertionError("generate-rss.yml : aucune étape d'enregistrement")


def depart_du_checkout(declencheur: str, tete_de_main: str) -> str:
    """Le commit que l'étape actions/checkout de generate-rss.yml met en place :
    sans `ref`, celui qui a déclenché le run ; avec `ref: main`, la tête de main
    au moment où l'étape s'exécute (src/input-helper.ts d'actions/checkout)."""
    donnees = yaml.safe_load((WORKFLOWS / "generate-rss.yml").read_text(encoding="utf-8"))
    checkout = next(etape for etape in donnees["jobs"]["generate"]["steps"]
                    if etape.get("uses", "").startswith("actions/checkout@"))
    ref = (checkout.get("with") or {}).get("ref")
    if ref is None:
        return declencheur
    if ref in ("main", "refs/heads/main"):
        return tete_de_main
    raise AssertionError(f"ref hors du périmètre de la simulation : {ref!r}")


@pytest.fixture
def env_git(tmp_path):
    """Un git isolé de la configuration du poste, avec une identité factice."""
    vide = tmp_path / "gitconfig-vide"
    vide.write_text("", encoding="utf-8")
    identite = {f"GIT_{role}_{champ}": valeur
                for role in ("AUTHOR", "COMMITTER")
                for champ, valeur in (("NAME", "Test"), ("EMAIL", "test@example.invalid"))}
    return {**os.environ, "GIT_CONFIG_GLOBAL": str(vide), "GIT_CONFIG_NOSYSTEM": "1", **identite}


def git(depot: Path, env: dict[str, str], *arguments: str) -> str:
    return subprocess.run(["git", *arguments], cwd=depot, env=env, check=True, timeout=60,
                          capture_output=True, text=True, encoding="utf-8").stdout.strip()


def generer(depot: Path, heure: str, article: str) -> None:
    """Ce que change toute génération : l'heure, dans status.json et index.html,
    et un article de plus dans l'historique."""
    historique = depot / "data" / "history.json"
    articles = json.loads(historique.read_text(encoding="utf-8")) if historique.exists() else []
    for chemin, contenu in ((historique, json.dumps(articles + [article], indent=2)),
                            (depot / "public" / "status.json",
                             json.dumps({"generated_at": heure}, indent=2)),
                            (depot / "public" / "index.html", f"<p>Généré le {heure}</p>")):
        chemin.parent.mkdir(parents=True, exist_ok=True)
        chemin.write_text(contenu + "\n", encoding="utf-8", newline="\n")


def test_une_generation_declenchee_avant_l_enregistrement_de_la_precedente_enregistre_sans_conflit(
        tmp_path, env_git):
    """Le 1er décembre 2026, deux demandes appliquées à une minute d'écart ont
    relancé deux générations. La seconde, repartie du commit qui l'avait
    déclenchée, a buté en enregistrant sur les fichiers que la première venait
    d'enregistrer (conflit dans public/status.json) : le domaine supprimé est
    resté affiché jusqu'à la génération suivante."""
    amorce = tmp_path / "amorce"
    amorce.mkdir()
    git(amorce, env_git, "init", "-q", "-b", "main")
    generer(amorce, "T0", "base")
    git(amorce, env_git, "add", "-A")
    git(amorce, env_git, "commit", "-q", "-m", "Génération initiale")
    git(tmp_path, env_git, "clone", "-q", "--bare", "amorce", "distant.git")
    declencheur = git(amorce, env_git, "rev-parse", "HEAD")

    # La génération précédente enregistre la sienne pendant que la suivante attend.
    git(tmp_path, env_git, "clone", "-q", "distant.git", "precedente")
    generer(tmp_path / "precedente", "T1", "A")
    git(tmp_path / "precedente", env_git, "commit", "-q", "-a", "-m", "Génération précédente")
    git(tmp_path / "precedente", env_git, "push", "-q")
    tete = git(tmp_path / "precedente", env_git, "rev-parse", "HEAD")

    # La suivante, déclenchée sur l'état initial, démarre enfin.
    espace = tmp_path / "espace"
    git(tmp_path, env_git, "clone", "-q", "distant.git", "espace")
    git(espace, env_git, "reset", "-q", "--hard", depart_du_checkout(declencheur, tete))
    generer(espace, "T2", "B")
    (espace / "etape.sh").write_text(etape_d_enregistrement(), encoding="utf-8", newline="\n")
    resultat = subprocess.run([bash(), "-e", "etape.sh"], cwd=espace, env=env_git, timeout=60,
                              capture_output=True, text=True, encoding="utf-8")

    assert resultat.returncode == 0, resultat.stdout + resultat.stderr
    distant = tmp_path / "distant.git"
    statut = json.loads(git(distant, env_git, "show", "main:public/status.json"))
    historique = json.loads(git(distant, env_git, "show", "main:data/history.json"))
    assert statut == {"generated_at": "T2"}
    assert historique == ["base", "A", "B"]
