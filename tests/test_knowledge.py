"""Knowledge: read and checked, errors are caught, versions go to knowledge_docs."""

import shutil
from pathlib import Path

import pytest
import yaml
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.knowledge import KNOWLEDGE_DIR, KnowledgeError, load, prompt_body, read_docs, sync
from core.models import KnowledgeDoc


@pytest.fixture
def kdir(tmp_path: Path) -> Path:
    """A copy of knowledge/ the test may break."""
    return Path(shutil.copytree(KNOWLEDGE_DIR, tmp_path / "knowledge"))


def edit_yaml(path: Path, change) -> None:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def test_real_knowledge_is_valid() -> None:
    k = load()
    assert k.problems == [] and k.warnings == []
    assert {"video_by_example"} <= set(k.recipes)
    assert {"krea_swap", "gemini_prep", "wan_soft"} <= set(k.tools)
    assert k.channels["tiktok"].dress_code == "fitted"
    assert k.settings.time.owner_tz == "UTC"
    assert k.settings.researcher.limits_usd_per_day == {"scrapecreators": 1.0, "gemini": 2.0}


def test_effective_needs_merge_generators() -> None:
    needs = load().effective_needs("video_by_example")
    assert needs["exemplar"] is True
    assert needs["duration_s"] == [6, 20]  # from wan_soft
    assert needs["face_height_min"] == 0.125  # from krea_swap


def test_reasons_flatten_frame_groups() -> None:
    r = load().reasons
    assert r.flat("frame")["frame.hair"] == ("Hair", "frame")
    assert r.flat("photo")["source.cuts"] == ("Cuts", "source")
    assert r.flat("idea")["not_trend"] == ("Not a trend", None)


def test_prompt_body_drops_header() -> None:
    assert prompt_body("<!-- header -->\n---\ntext {hair}\n") == "text {hair}"
    assert load().prompt("frame_prep").startswith("Edit this photo.")


CODE_DIRS = ("core", "brain", "producer", "researcher", "distributor", "analytics", "studio")
DATA_KEYS = {"gemini.prices"}  # keys are model names: code takes the whole dict


def test_settings_have_no_dead_numbers() -> None:
    """knowledge/settings.yaml holds only what the code reads. A key whose name is not in the code is a dead
    number: it promises behaviour that does not exist."""
    import re

    import yaml

    from core.settings import ROOT

    data = yaml.safe_load((ROOT / "knowledge" / "settings.yaml").read_text(encoding="utf-8"))
    code = "\n".join(p.read_text(encoding="utf-8") for d in CODE_DIRS for p in (ROOT / d).rglob("*.py"))
    dead: list[str] = []

    def walk(node: object, path: list[str]) -> None:
        if isinstance(node, dict) and ".".join(path) not in DATA_KEYS:
            for k, v in node.items():
                walk(v, [*path, str(k)])
        elif not re.search(rf"(?<![\w-]){re.escape(path[-1])}(?![\w-])", code):
            dead.append(".".join(path))

    walk(data, [])
    assert dead == [], dead


def test_frame_prep_keeps_motion_blur() -> None:
    """Motion blur is a sign of real footage; frame prep does not erase it."""
    body = load().prompt("frame_prep")
    assert "Remove any motion blur" not in body and "any motion blur, and the lighting" in body


def test_crlf_does_not_change_version(kdir: Path) -> None:
    p = kdir / "channels" / "tiktok.yaml"
    before = read_docs(kdir)[0]["channels/tiktok.yaml"].version
    p.write_bytes(p.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert read_docs(kdir)[0]["channels/tiktok.yaml"].version == before


@pytest.mark.parametrize(
    ("file", "change", "expected"),
    [
        (
            "recipes/video_by_example.yaml",
            lambda d: d["steps"].append({"id": "x", "tool": "nope"}),
            "unknown tool",
        ),
        ("recipes/video_by_example.yaml", lambda d: d["steps"][4]["on_reject"].update(foo="fail"), "on_reject"),
        ("recipes/video_by_example.yaml", lambda d: d.update(id="other"), "does not match the file name"),
        ("tools/wan_soft.yaml", lambda d: d["needs"].update(face_height_min=0.2), "face_height_min"),
        ("tools/wan_soft.yaml", lambda d: d["license"].update(us_ok=False), "does not allow the US audience"),
        ("channels/tiktok.yaml", lambda d: d.update(dress_code="hot"), "unknown dress code"),
        ("settings.yaml", lambda d: d["researcher"]["shares"].update(radar=0.5), "budget shares"),
        ("settings.yaml", lambda d: d["time"].update(owner_tz="Mars/Base"), "time zone"),
    ],
)
def test_broken_knowledge_is_caught(kdir: Path, file: str, change, expected: str) -> None:
    edit_yaml(kdir / file, change)
    with pytest.raises(KnowledgeError) as e:
        load(kdir)
    assert any(expected in p for p in e.value.problems), e.value.problems


def test_capability_without_generator_is_warning(kdir: Path) -> None:
    edit_yaml(kdir / "tools/wan_soft.yaml", lambda d: d.update(state="retired"))
    k = load(kdir)
    assert any("video_by_example" in w for w in k.warnings)


def test_sync_writes_each_version_once(s: Session, kdir: Path) -> None:
    k = load(kdir)
    assert sync(s, k) == {"total": len(k.docs), "new": len(k.docs)}
    assert sync(s, k)["new"] == 0

    edit_yaml(kdir / "channels/tiktok.yaml", lambda d: d.update(default_quota=3))
    k2 = load(kdir)
    assert sync(s, k2)["new"] == 1
    rows = s.scalars(select(KnowledgeDoc).where(KnowledgeDoc.path == "channels/tiktok.yaml")).all()
    assert len(rows) == 2 and {r.content["default_quota"] for r in rows} == {2, 3}
    prompts = sum(d.kind == "prompt" for d in k2.docs.values())
    assert s.scalar(select(func.count()).select_from(KnowledgeDoc).where(KnowledgeDoc.kind == "prompt")) == prompts
    readme = s.get(KnowledgeDoc, ("instructions/README.md", k2.version("instructions/README.md")))
    assert readme and readme.content["text"]
