"""Knowledge from knowledge/: reading, validation, a copy in knowledge_docs with a version hash.

Knowledge is edited only in git. The code reads it from here (`knowledge()`), and the database keeps a copy of every
version (`sync`), so that an idea, a job and a breakdown point to the exact version of a recipe, prompt and settings.
"""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import time
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.settings import ROOT

KNOWLEDGE_DIR = ROOT / "knowledge"
SUFFIXES = {".yaml", ".yml", ".md", ".json"}
FOLDER_KINDS = {
    "recipes": "recipe",
    "tools": "tool",
    "channels": "channel",
    "benchmarks": "benchmark",
    "prompts": "prompt",
    "workflows": "workflow",
    "formats": "format",
    "instructions": "instruction",  # instructions for the brain: channels, generators, photo, video, ideas
}
FILE_KINDS = {"settings.yaml": "settings", "taxonomy.yaml": "taxonomy", "reasons.yaml": "reasons"}
CAPABILITIES = {
    "photo_by_example",
    "photo_by_prompt",
    "frame_edit",
    "video_by_example",
    "video_from_frame",
    "video_by_reference",
    "upscale",
}
PROMPT_SEPARATOR = "---"
WORKFLOWS = "knowledge/workflows"  # the only place for generator workflow files


class KnowledgeError(Exception):
    """Knowledge failed validation — the machine does not start with it."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("knowledge failed validation:\n- " + "\n- ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Doc:
    path: str  # relative to knowledge/, with "/"
    kind: str
    version: str  # content hash
    content: Any  # YAML and JSON parsed, Markdown as text
    raw: str = field(repr=False)


# ── Schemas: what the code relies on is checked; extra fields are allowed ─────────────────────────────────────────


class _Open(BaseModel):
    model_config = ConfigDict(extra="allow")


class Window(_Open):
    start: time
    end: time

    @model_validator(mode="after")
    def _order(self) -> Window:
        if self.start >= self.end:
            raise ValueError(f"window {self.start}–{self.end}: the start must be before the end")
        return self


def _zone(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(f"unknown time zone {name!r}") from e
    return name


TZ = Annotated[str, AfterValidator(_zone)]


class Windows(_Open):
    timezone: TZ
    windows: list[Window]


class Step(_Open):
    id: str
    tool: str | None = None
    capability: str | None = None
    gate: str | None = None
    fanout: Literal["frame", "video"] | None = None  # assembly job: child jobs of one phase
    join: str | None = None  # id of the fanout step whose children we wait for
    params: dict[str, Any] = {}
    on_reject: dict[str, Any] = {}
    on_refusal: Literal["skip", "fail"] | None = None
    on_fail: dict[str, Any] = {}  # join: {drop: true} — a failed child drops out if enough children remain

    @model_validator(mode="after")
    def _one_kind(self) -> Step:
        kinds = [k for k in (self.tool, self.capability, self.gate, self.fanout, self.join) if k]
        if len(kinds) != 1:
            raise ValueError(f"step {self.id}: exactly one of tool, capability, gate, fanout, join is needed")
        if self.gate and not self.on_reject:
            raise ValueError(f"step {self.id}: a gate needs on_reject")
        if self.capability and self.capability not in CAPABILITIES:
            raise ValueError(f"step {self.id}: unknown capability {self.capability}")
        return self

    @property
    def kind(self) -> str:
        if self.fanout or self.join:
            return "fanout" if self.fanout else "join"
        return "tool" if self.tool else "generator" if self.capability else "gate"


class Recipe(_Open):
    id: str
    version: int
    title: str
    format: Literal["by_example", "by_prompt", "text"]
    output: Literal["video", "photo", "carousel", "text"]
    tier: Literal["free", "paid"]
    role: Literal["post", "part"] = "post"  # part — a child recipe: only an assembly job starts it
    needs: dict[str, Any]
    compatibility: dict[str, str] = {}
    steps: list[Step]
    expected: dict[str, float]

    @model_validator(mode="after")
    def _consistent(self) -> Recipe:
        ids = [s.id for s in self.steps]
        if len(ids) != len(set(ids)):
            raise ValueError("step ids repeat")
        if self.needs.get("exemplar") is not (self.format == "by_example"):
            raise ValueError("needs.exemplar must be true exactly for recipes by example")
        fanouts = {s.id for s in self.steps if s.fanout}
        for i, s in enumerate(self.steps):
            for rule in s.on_reject.values():
                if isinstance(rule, dict) and "retry" in rule and rule["retry"] not in ids[:i]:
                    raise ValueError(f"step {s.id}: retry points to a step that is not earlier ({rule['retry']})")
                if isinstance(rule, dict) and "redo" in rule and rule["redo"] not in fanouts & set(ids[:i]):
                    raise ValueError(f"step {s.id}: redo points to a step not an earlier fanout ({rule['redo']})")
            if s.join and s.join not in fanouts & set(ids[:i]):
                raise ValueError(f"step {s.id}: join waits for a step that is not an earlier fanout ({s.join})")
        return self


class Provider(_Open):
    kind: Literal["runninghub", "api"]
    workflow_id: str | None = None  # a literal RunningHub workflow id …
    workflow_id_env: str | None = None  # … or the name of the .env variable that holds it
    reference: str | None = None
    service: str | None = None
    model: str | None = None
    nodes: dict[str, str] = {}

    @model_validator(mode="after")
    def _required(self) -> Provider:
        if self.kind == "runninghub" and not (self.workflow_id or self.workflow_id_env):
            raise ValueError("provider runninghub needs workflow_id or workflow_id_env")
        if self.kind == "api" and (missing := [n for n in ("service", "model") if not getattr(self, n)]):
            raise ValueError(f"provider api needs fields: {', '.join(missing)}")
        return self


class Tool(_Open):
    id: str
    version: int
    kind: Literal["generator", "tool"]
    title: str
    state: Literal["candidate", "test", "active", "retired"]
    capability: str | None = None
    provider: Provider | None = None
    prompt: str | None = None
    needs: dict[str, Any] = {}
    price: dict[str, float] = {}
    license: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _generator(self) -> Tool:
        if self.kind == "generator":
            if self.capability not in CAPABILITIES:
                raise ValueError(f"generator without a known capability: {self.capability}")
            if not self.provider:
                raise ValueError("the generator has no provider")
            if not self.license or "us_ok" not in self.license:
                raise ValueError("the generator has no license with a us_ok field")
            if self.state == "active" and self.license["us_ok"] is False:
                raise ValueError("the license does not allow the US audience — the generator cannot be active")
        return self


class Channel(_Open):
    channel: str
    version: int
    platform: str
    tier: Literal["reach", "conversation", "warm", "money"]
    formats: list[dict[str, Any]]
    default_quota: int = Field(ge=0)
    default_windows: Windows | None = None
    exclusive: Literal["free", "paid"]
    dress_code: str
    rules: dict[str, Any]
    package: dict[str, Any]


class BenchmarkFile(_Open):
    path: str
    sha256: str


class BenchmarkItem(_Open):
    id: str
    files: dict[str, BenchmarkFile]


class Benchmark(_Open):
    capability: str
    version: int
    title: str
    items: list[BenchmarkItem]

    @model_validator(mode="after")
    def _known(self) -> Benchmark:
        if self.capability not in CAPABILITIES:
            raise ValueError(f"unknown capability {self.capability}")
        ids = [i.id for i in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("ids repeat in the set")
        return self


class FormatShots(_Open):
    """Shots of a format: how many, how long and of which kinds. Ranges are [from, to]."""

    count: tuple[int, int]
    seconds: tuple[float, float]
    kinds: dict[Literal["motion", "photo", "detail"], tuple[int, int]]

    @model_validator(mode="after")
    def _ranges(self) -> FormatShots:
        if not self.kinds:
            raise ValueError("kinds: at least one shot kind is needed")
        spans = {"count": self.count, "seconds": self.seconds} | {f"kinds.{k}": v for k, v in self.kinds.items()}
        for name, (a, b) in spans.items():
            if a < 0 or a > b:
                raise ValueError(f"{name}: [{a}, {b}] — invalid range")
        lo, hi = sum(v[0] for v in self.kinds.values()), sum(v[1] for v in self.kinds.values())
        if lo > self.count[1] or hi < self.count[0]:
            raise ValueError(f"shot kinds give {lo}–{hi} shots, but {self.count[0]}–{self.count[1]} are needed")
        return self


class FormatEdit(_Open):
    cut: Literal["none", "on_beat", "on_drop", "hard", "soft"]


class FormatSound(_Open):
    kind: Literal["exemplar", "trend_song", "trend_sound"]


class FormatDef(_Open):
    """A format definition — how a video is built. Tone and categories are checked against the taxonomy, shot lengths
    against the director settings."""

    id: str
    version: int
    title: str
    about: str
    family: Literal["single", "story"]
    start_status: Literal["trial", "main"] = "trial"
    story: dict[str, list[str]]
    shots: FormatShots
    edit: FormatEdit
    sound: FormatSound
    topics: list[Literal["trend_sound", "trend_format", "rubric", "week", "calendar"]]
    fits: dict[Literal["categories"], list[str]] = {}
    tone: list[str] = []

    @model_validator(mode="after")
    def _shape(self) -> FormatDef:
        if not self.story.get("rules"):
            raise ValueError("story.rules: rules for the scriptwriter are needed")
        if not self.topics:
            raise ValueError("topics: at least one topic source is needed")
        if self.family == "single" and self.shots.count != (1, 1):
            raise ValueError("a single format has exactly one shot")
        return self


class DirectorShots(_Open):
    min_s: float = Field(gt=0)
    motion_min_s: float
    max_s: float
    split_s: tuple[float, float]
    face_share_min: float = Field(ge=0, le=1)
    jerk_max: float = Field(gt=0)

    @model_validator(mode="after")
    def _order(self) -> DirectorShots:
        if not self.min_s <= self.motion_min_s <= self.max_s:
            raise ValueError("min_s ≤ motion_min_s ≤ max_s is required")
        if not self.motion_min_s <= self.split_s[0] <= self.split_s[1] <= self.max_s:
            raise ValueError("split_s: the split window is outside the motion shot limits")
        return self


class DirectorSettings(_Open):
    """Director thresholds. What the formulas rely on is checked strictly."""

    families: dict[Literal["single", "story"], str]
    shots: DirectorShots
    competitors: dict[str, Any] = {}
    topics: dict[str, Any] = {}
    script: dict[str, Any] = {}
    casting: dict[str, Any] = {}
    montage: dict[str, Any] = {}
    timing: dict[str, Any] = {}

    @model_validator(mode="after")
    def _families(self) -> DirectorSettings:
        if set(self.families) != {"single", "story"}:
            raise ValueError("families: both families are needed — single and story")
        return self


class TimeSettings(_Open):
    owner_tz: TZ
    owner_hours: Window
    audience_tz_default: TZ
    daily_report_at: time = time(20, 30)


class ResearcherSettings(_Open):
    limits_usd_per_day: dict[str, float]
    shares: dict[str, float]
    fixed_shares: list[str] = []
    signal: dict[str, float]
    scrapecreators: dict[str, Any]
    sounds: dict[str, Any]
    exploration: dict[str, Any] = {}
    queue: dict[str, Any] = {}
    dedup: dict[str, Any] = {}
    teen_off: dict[str, Any] = {"min_analyzed": 5, "max_share": 0.6}
    analysis: dict[str, Any] = {}
    prefilter_words: dict[str, list[str]]

    @field_validator("prefilter_words")
    @classmethod
    def _word_groups(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        if missing := {"minor", "school", "explicit", "ai"} - set(v):
            raise ValueError(f"prefilter word groups missing: {sorted(missing)}")
        return v

    @model_validator(mode="after")
    def _shares(self) -> ResearcherSettings:
        if abs(sum(self.shares.values()) - 1.0) > 1e-6:
            raise ValueError(f"collection budget shares sum to {sum(self.shares.values()):.2f}, not 1.0")
        if unknown := set(self.fixed_shares) - set(self.shares):
            raise ValueError(f"fixed_shares without a share: {sorted(unknown)}")
        return self


class CostAnomaly(_Open):
    factor: float = Field(gt=1)
    baseline_days: int = Field(ge=1)
    floor_usd_per_hour: dict[str, float]

    @field_validator("floor_usd_per_hour")
    @classmethod
    def _default(cls, v: dict[str, float]) -> dict[str, float]:
        if "default" not in v:
            raise ValueError("floor_usd_per_hour.default is needed")
        return v

    def floor(self, module: str) -> float:
        return self.floor_usd_per_hour.get(module, self.floor_usd_per_hour["default"])


class Safeguards(_Open):
    stuck_task_hours: float = Field(gt=0)
    cost_anomaly: CostAnomaly


class SettingsDoc(_Open):
    version: int
    time: TimeSettings
    researcher: ResearcherSettings
    brain: dict[str, Any]
    producer: dict[str, Any]
    distributor: dict[str, Any]
    analytics: dict[str, Any]
    safeguards: Safeguards
    retention: dict[str, int]
    vectors: dict[str, Any] = {}
    gemini: dict[str, Any]
    director: DirectorSettings


class Taxonomy(_Open):
    version: int
    categories: dict[str, str]
    action_types: list[str]
    outfit_levels: dict[str, str]
    dress_code_order: list[str]
    dress_code_rules: dict[str, str] = {}
    tones: dict[str, str] = {}

    @model_validator(mode="after")
    def _levels(self) -> Taxonomy:
        if bad := {k: v for k, v in self.outfit_levels.items() if v not in self.dress_code_order}:
            raise ValueError(f"outfit levels point to an unknown dress code: {bad}")
        return self

    def allowed(self, outfit_level: str, dress_code: str) -> bool:
        """Whether an outfit level fits a channel with this dress code."""
        need = self.outfit_levels[outfit_level]
        return self.dress_code_order.index(need) <= self.dress_code_order.index(dress_code)


class Reasons(_Open):
    version: int
    gates: dict[str, Any]
    outside_sample: list[str]
    researcher: dict[str, dict[str, str]]

    @model_validator(mode="after")
    def _gates(self) -> Reasons:
        for gate, body in self.gates.items():
            if isinstance(body, str):
                if not isinstance(self.gates.get(body), dict):
                    raise ValueError(f"gate {gate} points to an unknown gate {body}")
            elif not isinstance(body, dict) or not body:
                raise ValueError(f"gate {gate}: a dict of reasons is needed")
        return self

    def of(self, gate: str) -> dict[str, Any]:
        body = self.gates[gate]
        return self.gates[body] if isinstance(body, str) else body

    def flat(self, gate: str) -> dict[str, tuple[str, str | None]]:
        """Code → (label, group). The group is frame or source for the frame gate, otherwise None."""
        out: dict[str, tuple[str, str | None]] = {}
        for k, v in self.of(gate).items():
            if isinstance(v, dict):
                for code, label in v.items():
                    out[f"{k}.{code}"] = (label, k)
            else:
                out[k] = (v, None)
        return out


# ── Reading ──────────────────────────────────────────────────────────────────────────────────────────────────────


def _kind(rel: Path) -> str | None:
    if len(rel.parts) == 1:
        return FILE_KINDS.get(rel.name)
    return FOLDER_KINDS.get(rel.parts[0])


def _version(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def read_docs(root: Path = KNOWLEDGE_DIR) -> tuple[dict[str, Doc], list[str]]:
    """All knowledge files and read errors. The hash ignores line endings (a Windows checkout is the same version)."""
    docs: dict[str, Doc] = {}
    problems: list[str] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix not in SUFFIXES:
            continue
        rel = p.relative_to(root)
        path = rel.as_posix()
        kind = _kind(rel)
        if kind is None:
            problems.append(f"{path}: file outside the known places in knowledge/")
            continue
        text = p.read_text(encoding="utf-8").replace("\r\n", "\n")
        try:
            if p.suffix in (".yaml", ".yml"):
                content: Any = yaml.safe_load(text)
            elif p.suffix == ".json":
                content = json.loads(text)
            else:
                content = text
        except (yaml.YAMLError, json.JSONDecodeError) as e:
            problems.append(f"{path}: cannot be read — {e}")
            continue
        docs[path] = Doc(path, kind, _version(text), content, text)
    return docs, problems


def prompt_body(text: str) -> str:
    """Prompt text without the comment header: everything after the first "---" line."""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if line.strip() == PROMPT_SEPARATOR:
            return "\n".join(lines[i + 1 :]).strip()
    return text.strip()


def _errors(e: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, err['loc'])) or '—'}: {err['msg']}" for err in e.errors())


class Knowledge:
    """Validated knowledge. Errors go to problems; the machine does not start with them (load)."""

    def __init__(self, docs: dict[str, Doc], problems: list[str] | None = None) -> None:
        self.docs = docs
        self.problems: list[str] = list(problems or [])
        self.warnings: list[str] = []
        self.recipes: dict[str, Recipe] = {}
        self.tools: dict[str, Tool] = {}
        self.channels: dict[str, Channel] = {}
        self.benchmarks: dict[str, Benchmark] = {}
        self.formats: dict[str, FormatDef] = {}
        self.settings: SettingsDoc | None = None
        self.taxonomy: Taxonomy | None = None
        self.reasons: Reasons | None = None
        self._parse()
        self._cross_check()

    # Parsing by schemas
    def _parse(self) -> None:
        singles = {"settings": SettingsDoc, "taxonomy": Taxonomy, "reasons": Reasons}
        groups: dict[str, tuple[type[BaseModel], dict[str, Any], str]] = {
            "recipe": (Recipe, self.recipes, "id"),
            "tool": (Tool, self.tools, "id"),
            "channel": (Channel, self.channels, "channel"),
            "benchmark": (Benchmark, self.benchmarks, "capability"),
            "format": (FormatDef, self.formats, "id"),
        }
        for d in self.docs.values():
            if d.kind in singles:
                try:
                    setattr(self, d.kind, singles[d.kind].model_validate(d.content))
                except ValidationError as e:
                    self.problems.append(f"{d.path}: {_errors(e)}")
            elif d.kind in groups:
                model, target, key = groups[d.kind]
                try:
                    obj = model.model_validate(d.content)
                except ValidationError as e:
                    self.problems.append(f"{d.path}: {_errors(e)}")
                    continue
                ident = getattr(obj, key)
                if ident != Path(d.path).stem:
                    self.problems.append(f"{d.path}: {key} {ident!r} does not match the file name")
                target[ident] = obj
        for kind in singles:
            if getattr(self, kind) is None and not any(p.startswith(f"{kind}.yaml") for p in self.problems):
                self.problems.append(f"{kind}.yaml: file missing")

    # Links between files
    def _cross_check(self) -> None:
        # One place for working generators: the card in tools/, its workflow in workflows/.
        used: set[str] = set()
        for t in self.tools.values():
            for ref in (t.provider and t.provider.reference,):
                if ref and not ref.startswith(f"{WORKFLOWS}/"):
                    self.problems.append(f"tools/{t.id}.yaml: workflow {ref} is not in {WORKFLOWS}/")
                if ref:
                    used.add(ref)
            for ref in (t.prompt, t.provider and t.provider.reference):
                if ref and not (ROOT / ref).is_file():
                    self.problems.append(f"tools/{t.id}.yaml: file {ref} missing")
        for d in self.docs.values():
            if d.kind == "workflow" and f"knowledge/{d.path}" not in used:
                self.problems.append(f"{d.path}: workflow without a generator card in tools/")
        for b in self.benchmarks.values():  # set files are not in git: missing or changed — a warning
            for item in b.items:
                for role, f in item.files.items():
                    path = ROOT / f.path
                    if not path.is_file():
                        self.warnings.append(f"benchmarks/{b.capability}.yaml: {item.id}.{role} — no file {f.path}")
                    elif hashlib.sha256(path.read_bytes()).hexdigest()[:16] != f.sha256:
                        self.warnings.append(f"benchmarks/{b.capability}.yaml: {item.id}.{role} — file changed")
        if self.taxonomy:
            for c in self.channels.values():
                if c.dress_code not in self.taxonomy.dress_code_order:
                    self.problems.append(f"channels/{c.channel}.yaml: unknown dress code {c.dress_code}")
        self._check_formats()
        for r in self.recipes.values():
            where = f"recipes/{r.id}.yaml"
            for s in r.steps:
                if s.tool and (s.tool not in self.tools or self.tools[s.tool].kind != "tool"):
                    self.problems.append(f"{where}: step {s.id} points to an unknown tool {s.tool}")
                if s.capability and not self.generators(s.capability):
                    self.warnings.append(f"{where}: capability {s.capability} has no active generator")
                if s.gate and self.reasons:
                    if s.gate not in self.reasons.gates:
                        self.problems.append(f"{where}: step {s.id} — unknown gate {s.gate}")
                    else:
                        groups = {k for k, v in self.reasons.of(s.gate).items() if isinstance(v, dict)}
                        allowed = groups | {"any"} if groups else {"any"}
                        if bad := set(s.on_reject) - allowed:
                            msg = f"step {s.id} — on_reject {sorted(bad)}, allowed {sorted(allowed)}"
                            self.problems.append(f"{where}: {msg}")
            try:
                self.effective_needs(r.id)
            except ValueError as e:
                self.problems.append(f"{where}: {e}")

    def _check_formats(self) -> None:
        """Tone and categories of a format come from the taxonomy; story shot lengths stay within director limits."""
        shots = self.settings.director.shots if self.settings else None
        for f in self.formats.values():
            where = f"formats/{f.id}.yaml"
            if self.taxonomy:
                if bad := set(f.tone) - set(self.taxonomy.tones):
                    self.problems.append(f"{where}: unknown tone {sorted(bad)}")
                if bad := set(f.fits.get("categories", [])) - set(self.taxonomy.categories):
                    self.problems.append(f"{where}: unknown categories {sorted(bad)}")
            if shots and f.family == "story":
                lo, hi = f.shots.seconds
                if lo < shots.min_s or hi > shots.max_s:
                    self.problems.append(f"{where}: shots {lo}–{hi} s outside the limits {shots.min_s}–{shots.max_s} s")
                if f.shots.kinds.get("motion", (0, 0))[1] > 0 and hi < shots.motion_min_s:
                    need = shots.motion_min_s
                    self.problems.append(f"{where}: a motion shot needs ≥ {need} s, the format gives up to {hi} s")

    # Access
    def generators(self, capability: str, states: tuple[str, ...] = ("active",)) -> list[Tool]:
        found = [t for t in self.tools.values() if t.kind == "generator" and t.capability == capability]
        return sorted((t for t in found if t.state in states), key=lambda t: t.id)

    def effective_needs(self, recipe_id: str) -> dict[str, Any]:
        """Recipe needs together with the needs of the active generators of its steps. A conflict is an error."""
        r = self.recipes[recipe_id]
        needs = dict(r.needs)
        origin = dict.fromkeys(needs, "recipe")
        for s in r.steps:
            for g in self.generators(s.capability) if s.capability else []:
                for k, v in g.needs.items():
                    if k in needs and needs[k] != v:
                        raise ValueError(f"need {k}: {needs[k]!r} ({origin[k]}) and {v!r} ({g.id})")
                    needs[k], origin[k] = v, g.id
        return needs

    def prompt(self, name: str) -> str:
        return prompt_body(self.docs[f"prompts/{name}.md"].content)

    def version(self, path: str) -> str:
        return self.docs[path].version


def load(root: Path = KNOWLEDGE_DIR) -> Knowledge:
    """Read and validate knowledge; on errors — KnowledgeError."""
    docs, problems = read_docs(root)
    k = Knowledge(docs, problems)
    if k.problems:
        raise KnowledgeError(k.problems)
    return k


@lru_cache
def knowledge() -> Knowledge:
    return load()


# ── Copy in the database ─────────────────────────────────────────────────────────────────────────────────────────


def _content(d: Doc) -> Any:
    if isinstance(d.content, str):
        return {"text": d.raw}
    return json.loads(json.dumps(d.content, default=str))  # YAML dates as strings


def sync(s: Session, k: Knowledge | None = None) -> dict[str, int]:
    """Write the versions knowledge_docs does not have yet. Old versions stay — records point to them."""
    from core.models import KnowledgeDoc

    k = k or knowledge()
    have = {tuple(r) for r in s.execute(select(KnowledgeDoc.path, KnowledgeDoc.version))}
    new = 0
    for d in k.docs.values():
        if (d.path, d.version) not in have:
            s.add(KnowledgeDoc(path=d.path, kind=d.kind, version=d.version, content=_content(d)))
            new += 1
    s.flush()
    return {"total": len(k.docs), "new": new}


def sync_formats(s: Session, k: Knowledge | None = None) -> dict[str, int]:
    """Starting formats from knowledge/formats/ → the formats table.

    The definition and its version come from git, the status lives in the database. A new format is a candidate. A
    candidate moves to the status from knowledge (`start_status`: trial or main) once its family has a recipe: the
    brain never picks a format without a working recipe. A format removed from git stays in the database — ideas point
    to it."""
    from core import status
    from core.models import Format

    k = k or knowledge()
    families = k.settings.director.families if k.settings else {}
    out = {"total": 0, "new": 0, "updated": 0, "promoted": 0}
    for f in k.formats.values():
        doc = k.docs[f"formats/{f.id}.yaml"]
        row = s.get(Format, f.id)
        if row is None:
            row = Format(id=f.id, title=f.title, family=f.family, definition=_content(doc), version=doc.version)
            status.created(s, row, "knowledge", "starting format from knowledge/formats/")
            out["new"] += 1
        elif row.version != doc.version:
            row.title, row.family, row.definition, row.version = f.title, f.family, _content(doc), doc.version
            out["updated"] += 1
        if row.status == "candidate" and families.get(f.family) in k.recipes:
            status.move(s, row, f.start_status, "knowledge", f"the recipe of family {f.family} is in knowledge")
            out["promoted"] += 1
        out["total"] += 1
    s.flush()
    return out
