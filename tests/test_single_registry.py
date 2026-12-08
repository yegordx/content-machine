"""One place for working generators: cards in knowledge/tools/ and files in knowledge/workflows/.

Code takes a generator only from the knowledge registry. A workflow file path or a RunningHub workflow id in code
is an error: it would be a second place where the generator lives.
"""

import re
import shutil
from pathlib import Path

import pytest
import yaml

from core.knowledge import KNOWLEDGE_DIR, KnowledgeError, load
from core.settings import ROOT

CODE = ["core", "researcher", "brain", "producer", "studio", "distributor", "analytics"]
WORKFLOW_FILE = re.compile(r"""["'][^"']*workflows?/[^"']*\.json["']""", re.IGNORECASE)
RUNNINGHUB_ID = re.compile(r"""["']\d{18,20}["']""")


def code_files() -> list[Path]:
    return [p for m in CODE for p in (ROOT / m).rglob("*.py") if "migrations" not in p.parts]


def test_no_workflow_paths_or_ids_in_code() -> None:
    found = []
    for p in code_files():
        text = p.read_text(encoding="utf-8")
        for rx in (WORKFLOW_FILE, RUNNINGHUB_ID):
            found += [f"{p.relative_to(ROOT)}: {m.group(0)}" for m in rx.finditer(text)]
    assert found == [], "generator described in code, not in knowledge/: " + "; ".join(found)


def test_every_workflow_has_a_card_and_lives_in_one_place(tmp_path: Path) -> None:
    k = load()
    refs = {t.provider.reference for t in k.tools.values() if t.provider and t.provider.kind != "api"}
    assert refs and all(r.startswith("knowledge/workflows/") for r in refs)

    kdir = Path(shutil.copytree(KNOWLEDGE_DIR, tmp_path / "knowledge"))
    (kdir / "workflows" / "orphan.json").write_text("{}", encoding="utf-8")
    with pytest.raises(KnowledgeError) as e:
        load(kdir)
    assert any("without a generator card" in p for p in e.value.problems)


def test_card_pointing_outside_registry_is_rejected(tmp_path: Path) -> None:
    kdir = Path(shutil.copytree(KNOWLEDGE_DIR, tmp_path / "knowledge"))
    card = kdir / "tools" / "krea_swap.yaml"
    data = yaml.safe_load(card.read_text(encoding="utf-8"))
    data["provider"]["reference"] = "General Workflows/some_workflow.json"
    card.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    with pytest.raises(KnowledgeError) as e:
        load(kdir)
    assert any("is not in knowledge/workflows/" in p for p in e.value.problems)
