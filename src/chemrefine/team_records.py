"""Portable workflow, result and dataset revisions. Opening a document never runs its code."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
from collections.abc import Callable, Hashable
from contextlib import ExitStack
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from chemrefine import ids, input_tree, io, portable_files, workflows
from chemrefine.catalog_models import Digest, Producer, ResultManifest, digest
from chemrefine.config import STEP_OPTION_PATHS, Config
from chemrefine.engines.api import (
    AuxFileConsuming,
    InputFileOptions,
    JobExecutable,
    TemplateDriven,
    get_step_engine,
)
from chemrefine.errors import ChemRefineError, ConfigError
from chemrefine.validate import effective_header

__all__ = [
    "Dataset",
    "Edge",
    "Member",
    "Result",
    "Workflow",
    "WorkflowFile",
    "bundled_workflow",
    "checkout",
    "read_workflow",
]

_MAX_FILE = 8 * 1024 * 1024
_MAX_TOTAL = 16 * 1024 * 1024
_MAX_FILES = 512
_MAX_YAML = 256 * 1024
_PRIVATE_NAME = re.compile(
    r"(?i)(?:^|[._/-])(?:credentials?|secrets?|tokens?|passwords?|api[._-]?key|id_rsa)(?:[._/-]|$)"
)
_PRIVATE_TEXT = re.compile(
    r"(?i)-----BEGIN [^-]*PRIVATE KEY-----|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|"
    r"(?:api[_-]?key|access[_-]?key(?:_id)?|secret|token|password|authorization|private_key)"
    r"""["']?\s*[:=]|crn:v1:|(?:^|[\s'"=])(?:~|/home|/Users|/root)/"""
)
_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}")


def _check(ok: bool) -> None:
    """Reject unsafe or incomplete input without reflecting its contents."""
    if not ok:
        raise ValueError("Expected portable, complete workflow inputs without secrets or links.")


def _public(text: str) -> str:
    """Keep searchable metadata bounded, readable and free of recognizable secrets."""
    _check(text.isprintable() and text == text.strip() and not _PRIVATE_TEXT.search(text))
    return text


_Title = Annotated[str, Field(min_length=1, max_length=256), AfterValidator(_public)]
_Description = Annotated[str, Field(min_length=1, max_length=2048), AfterValidator(_public)]
_Quantity = Literal[
    "energy_hartree",
    "forces_ev_per_a",
    "frequencies",
    "imaginary_freqs",
    "gibbs_hartree",
    "enthalpy_hartree",
    "energy_zpe_hartree",
]


class _Record(BaseModel):
    """A strict and deeply immutable record with closed fields."""

    model_config = ConfigDict(
        frozen=True,
        strict=True,
        extra="forbid",
        allow_inf_nan=False,
        hide_input_in_errors=True,
    )


class Edge(_Record):
    """One occurrence of a dependency, ordered within its owning revision."""

    target: Digest
    role: Producer
    ordinal: int = Field(ge=0)
    coefficient: float | None = None

    @field_validator("coefficient")
    @classmethod
    def _canonical_zero(cls, value: float | None) -> float | None:
        """SQLite stores both signs of zero as +0. Keep bundle hashes portable."""
        return 0.0 if value == 0.0 else value


def _ordered(edges: tuple[Edge, ...]) -> None:
    """Preserve repeated references while requiring an unambiguous order."""
    if any(i != edge.ordinal for i, edge in enumerate(edges)):
        raise ValueError("Dependency ordinals must start at zero and be consecutive.")


class _Document(_Record):
    """An immutable content revision independent of server, ownership and permissions."""

    @property
    def revision(self) -> str:
        """Digest the entire document including pinned inputs and their order."""
        return digest(self.model_dump(mode="json"))


class _Named(_Document):
    """Metadata shared by authored datasets and workflow definitions."""

    key: Producer
    version: Producer
    title: _Title
    description: _Description | None = None
    license: _Title | None = None
    tags: tuple[_Title, ...] = Field(default=(), max_length=64)

    def _terms(self) -> str:
        """Build searchable metadata without including code or structure contents."""
        return " ".join(
            (
                self.key,
                self.version,
                self.title,
                self.description or "",
                self.license or "",
                *self.tags,
            )
        )


class Result(_Document):
    """A scientific manifest and the depositor's explicit, separately pinned associations."""

    kind: Literal["result"] = "result"
    manifest: ResultManifest
    workflow: Digest | None = None
    parents: tuple[Edge, ...] = ()

    @model_validator(mode="after")
    def _parents(self) -> Self:
        """Reserve the workflow role for the dedicated workflow association."""
        _ordered(self.parents)
        if any(edge.role == "workflow" for edge in self.parents):
            raise ValueError("Use the result's workflow field for its workflow association.")
        return self

    @property
    def key(self) -> str:
        """Identify the source collection by the manifest's producer."""
        return self.manifest.producer

    @property
    def version(self) -> str:
        """Identify the invocation rather than its mutable host directory."""
        return self.manifest.run_id

    @property
    def title(self) -> str:
        """Preserve the manifest's human-readable label."""
        return self.manifest.label

    def keywords(self) -> str:
        """Include engine and scientific method names, without local paths."""
        terms = [self.key, self.version, self.title, self.manifest.evidence]
        for step in self.manifest.steps:
            terms.extend(
                filter(
                    None,
                    (step.engine, step.name, step.operation, step.algorithm, step.basis, step.xc),
                )
            )
        return " ".join(terms)

    def edges(self) -> tuple[Edge, ...]:
        """A workflow association is a declaration and does not certify generation."""
        if self.workflow is None:
            return self.parents
        return (
            *self.parents,
            Edge(target=self.workflow, role="workflow", ordinal=len(self.parents)),
        )


class Member(_Record):
    """Select a specific observation, never a geometry match or the current latest result."""

    result: Digest
    step: int = Field(ge=1)
    ordinal: int = Field(ge=0)
    split: Producer = "unspecified"
    role: Producer = "member"
    labels: tuple[_Quantity, ...] = ()
    selected: bool | None = None

    @property
    def identity(self) -> tuple[str, int, int]:
        """Repeated uses of the same observation must agree on its split."""
        return self.result, self.step, self.ordinal

    @model_validator(mode="after")
    def _labels(self) -> Self:
        """Request a given quantity at most once in a single selection."""
        if len(set(self.labels)) != len(self.labels):
            raise ValueError("Repeated label in a dataset member.")
        return self


class Dataset(_Named):
    """A frozen selection retaining duplicates, member roles and declared partitions."""

    kind: Literal["dataset"] = "dataset"
    source_query: _Description | None = None
    members: tuple[Member, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _partitions(self) -> Self:
        """A single observation cannot leak across training and evaluation splits."""
        splits: dict[tuple[str, int, int], str] = {}
        for member in self.members:
            if splits.setdefault(member.identity, member.split) != member.split:
                raise ValueError("An observation cannot belong to conflicting splits.")
        return self

    def validate_sources(self, sources: dict[str, Result]) -> None:
        """Bind the selection to exact result revisions and check every requested label."""
        for revision in {member.result for member in self.members}:
            result = sources.get(revision)
            if not isinstance(result, Result) or result.revision != revision:
                raise ConfigError("Dataset requires each pinned result revision.")
        for member in self.members:
            try:
                stage = sources[member.result].manifest.steps[member.step - 1]
                observation = stage.observations[member.ordinal]
            except IndexError:
                raise ConfigError("Dataset refers to a missing step or observation.") from None
            if member.selected is not None and member.selected != (
                member.ordinal in stage.selected
            ):
                raise ConfigError("Dataset selection disagrees with the recorded survivors.")
            if (stage.passthrough and member.labels) or any(
                getattr(observation, label) is None for label in member.labels
            ):
                raise ConfigError("Dataset member lacks a requested quantity.")

    def edges(self) -> tuple[Edge, ...]:
        """Represent each selection once, in dataset order, including repeated targets."""
        return tuple(
            Edge(target=m.result, role=m.role, ordinal=i) for i, m in enumerate(self.members)
        )

    def keywords(self) -> str:
        """Expose the labels and split names used by this frozen selection."""
        terms = dict.fromkeys(term for m in self.members for term in (m.role, m.split, *m.labels))
        return " ".join((self._terms(), self.source_query or "", *terms))


def _relative(name: str) -> str:
    """Accept canonical unambiguous relative names before any filesystem operation."""
    parts = name.split("/")
    _check(
        len(parts) <= 8
        and all(_PART.fullmatch(part) and input_tree.portable(part) for part in parts)
        and not _PRIVATE_NAME.search(name)
    )
    return name


class WorkflowFile(_Record):
    """An exact UTF-8 file with its original line endings and independently verifiable digest."""

    path: Annotated[str, AfterValidator(_relative)]
    text: str = Field(min_length=1, max_length=_MAX_FILE)
    sha256: Digest

    @model_validator(mode="after")
    def _contents(self) -> Self:
        """Check imported bytes, never evaluating templates or following references."""
        data = self.text.encode()
        limit = _MAX_YAML if self.path == "input.yaml" else _MAX_FILE
        _check(len(data) <= limit and hashlib.sha256(data).hexdigest() == self.sha256)
        _check(
            bool(self.text.strip())
            and "\0" not in self.text
            and not _PRIVATE_TEXT.search(self.text)
        )
        if self.path.endswith((".xyz", ".extxyz")):
            _check(bool(re.match(r"\ufeff?\s*[1-9]\d*[ \t]*[\r\n]", self.text)))
        if self.path.endswith(".csv"):
            _check("smiles" in self.text.partition("\n")[0].casefold())
        return self

    @classmethod
    def from_text(cls, path: str, text: str) -> Self:
        """Hash a local file without normalizing Unicode or newlines."""
        return cls(path=path, text=text, sha256=hashlib.sha256(text.encode()).hexdigest())


class _Definition(yaml.SafeLoader):
    """Read standard YAML values, refusing silently overwritten options and private keys."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        """Ensure the document has just one interpretation at each mapping level."""
        result = super().construct_mapping(node, deep=deep)
        _check(len(result) == len(node.value))
        _check(not any(_PRIVATE_NAME.search(str(key)) for key in result))
        return result


def _config(text: str) -> Config:
    """Parse data-only YAML, refusing aliases, external references and local interpreters."""
    _check(not any(isinstance(t, yaml.tokens.AliasToken) for t in yaml.scan(text)))
    loader = _Definition(text)
    try:
        raw = loader.get_single_data()
    finally:
        loader.dispose()
    _check(isinstance(raw, dict) and "~" not in text)
    cfg = Config.model_validate(raw)
    _relative(cfg.template_dir.as_posix())
    _relative(cfg.output_dir.as_posix())
    _check(cfg.template_dir != cfg.output_dir)
    if cfg.scratch_dir not in (None, Path("/scratch")):
        _relative(cfg.scratch_dir.as_posix())
    for name, value in cfg.executables.items():
        # Public examples use program-named absolute placeholders. Do not follow them.
        path = Path(value)
        _check(
            bool(_PART.fullmatch(name))
            and (
                bool(_PART.fullmatch(value))
                or (
                    (path.is_absolute() or value.startswith("/"))
                    and path.name == name
                    and ".." not in path.parts
                    and (path.parts[1] == name or path.parent == Path("/path/to"))
                )
            )
        )
    for step in cfg.steps:
        _check("backend_python" not in step.options)
        for key in STEP_OPTION_PATHS:
            if key in step.options:
                path = Path(step.options[key])
                _check(path.is_relative_to(cfg.output_dir))
                _relative(path.as_posix())
    return cfg


def _required(config: Config, read: Callable[[str], str]) -> set[str]:
    """Find the seed, per-step templates, scheduler headers and quoted auxiliary geometries."""
    seed = config.input or config.default_input()
    _check(seed.suffix in (".xyz", ".extxyz", ".csv"))
    names = {"input.yaml", _relative(seed.as_posix())}
    for step in config.steps:
        engine = get_step_engine(step)
        if isinstance(engine, InputFileOptions):
            # Payload references need a separate, typed artifact transfer.
            _check(not engine.input_file_options(step.engine_options()))
        if isinstance(engine, JobExecutable):
            header = effective_header(config, step, engine)
            _check(header.endswith((".header", ".sbatch", ".slurm", ".sh")))
            names.add(_relative((config.template_dir / header).as_posix()))
        if isinstance(engine, TemplateDriven):
            path = ids.step_template_path(
                config.template_dir,
                step.step,
                template=step.template,
                suffix=engine.template_suffix,
            )
            name = _relative(path.as_posix())
            _check(path.suffix == "." + engine.template_suffix)
            names.add(name)
            if isinstance(engine, AuxFileConsuming):
                for quoted in re.findall(r'"([^"\n]+)"', read(name)):
                    candidate = Path(os.path.normpath(path.parent / quoted))
                    _check(not quoted.startswith(("/", "~")) and ".." not in candidate.parts)
                    if candidate.suffix in (".xyz", ".pc", ".chg"):
                        names.add(_relative(candidate.as_posix()))
    return names


class Workflow(_Named):
    """Pinned assets and input revisions independent of the installed example library."""

    kind: Literal["workflow"] = "workflow"
    files: tuple[WorkflowFile, ...] = Field(min_length=1, max_length=_MAX_FILES)
    inputs: tuple[Edge, ...] = ()
    library_id: Producer | None = None
    library_version: Producer | None = None
    category: _Title | None = None
    system: _Title | None = None
    authors: _Title | None = None
    doi: _Title | None = None

    @model_validator(mode="after")
    def _bundle(self) -> Self:
        """Validate untrusted imported records as strictly as local submissions."""
        _ordered(self.inputs)
        _check((self.library_id is None) == (self.library_version is None))
        texts = {item.path: item.text for item in self.files}
        _check(tuple(sorted(texts)) == tuple(f.path for f in self.files))
        _check(len({path.casefold() for path in texts}) == len(texts))
        _check(sum(len(text.encode()) for text in texts.values()) <= _MAX_TOTAL)
        try:
            config = _config(texts["input.yaml"])
            needed = _required(config, texts.__getitem__)
        except (KeyError, TypeError, ValueError, ChemRefineError, yaml.YAMLError, RecursionError):
            raise ValueError("Invalid portable workflow definition or missing template.") from None
        optional = {"templates/cpu.slurm.header", "templates/cuda.slurm.header"}
        _check(needed <= texts.keys() <= needed | optional)
        return self

    @property
    def engines(self) -> tuple[str, ...]:
        """List engines in first-use order for search without opening a workspace."""
        config = _config(next(file.text for file in self.files if file.path == "input.yaml"))
        return tuple(dict.fromkeys(step.engine for step in config.steps))

    def keywords(self) -> str:
        """Index descriptive metadata, origin and engines, never the workflow code."""
        return " ".join(
            filter(
                None,
                (
                    self._terms(),
                    self.library_id,
                    self.library_version,
                    self.category,
                    self.system,
                    self.authors,
                    self.doi,
                    *self.engines,
                ),
            )
        )

    def edges(self) -> tuple[Edge, ...]:
        """Preserve the authored order of external revision inputs."""
        return self.inputs


def bundled_workflow(
    identifier: str, *, key: str | None = None, version: str | None = None
) -> Workflow:
    """Record a library definition and its original library revision without copying to disk."""
    row = workflows.load(identifier)
    files = workflows.files(identifier, version=row["version"])
    try:
        return Workflow(
            key=key if key is not None else identifier,
            version=version if version is not None else row["version"],
            library_id=identifier,
            library_version=row["version"],
            files=tuple(WorkflowFile.from_text(name, files[name]) for name in sorted(files)),
            title=row["title"],
            description=row.get("description"),
            category=row.get("category"),
            system=row.get("system"),
            authors=row.get("authors"),
            doi=row.get("doi"),
        )
    except ValueError:
        raise ConfigError("Invalid library workflow or team metadata.") from None


def _read(root: input_tree.Directory, name: str, remaining: int) -> WorkflowFile:
    """Open each component under one stable handle without following links or blocking on pipes."""
    parts = Path(_relative(name)).parts
    with io.user_write(Path(name)), ExitStack() as stack:
        parent = root
        for part in parts[:-1]:
            parent = stack.enter_context(input_tree.directory(Path(part), parent))
        with input_tree.file(parent, parts[-1]) as stream:
            info = os.fstat(stream.fileno())
            limit = min(remaining, _MAX_YAML if name == "input.yaml" else _MAX_FILE)
            _check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= limit)
            data = stream.read(limit + 1)
            _check(len(data) == info.st_size)
    return WorkflowFile.from_text(name, data.decode("utf-8"))


def read_workflow(directory: Path, *, key: str, version: str, title: str) -> Workflow:
    """Record only declared files. Ignore history, outputs and unrelated working files."""
    try:
        directory = io.expand_user_path(str(directory))
        _check(directory.resolve(strict=True) == directory)
        files: dict[str, WorkflowFile] = {}
        remaining = _MAX_TOTAL
        with input_tree.directory(directory) as root:

            def read(name: str) -> str:
                nonlocal remaining
                if name not in files:
                    _check(len(files) < _MAX_FILES)
                    item = files[name] = _read(root, name, remaining)
                    remaining -= len(item.text.encode())
                return files[name].text

            config = _config(read("input.yaml"))
            for name in sorted(_required(config, read)):
                read(name)
        return Workflow(
            key=key, version=version, title=title, files=tuple(files[k] for k in sorted(files))
        )
    except (ChemRefineError, OSError, ValueError, TypeError, yaml.YAMLError, RuntimeError):
        raise ConfigError(
            "Invalid workflow. Check metadata and required portable input files."
        ) from None


def checkout(workflow: Workflow, destination: Path) -> None:
    """Write one explicitly chosen revision to a new private directory. Never execute it."""
    try:
        checked = Workflow.model_validate_json(workflow.model_dump_json())
        root = io.expand_user_path(str(destination))
        _check(root.parent.resolve(strict=True) == root.parent)
        with io.user_write(root):
            portable_files.mkdir_private(root)
            try:
                for item in checked.files:
                    io.atomic_write(root / item.path, item.text.encode(), mode=0o600)
            except BaseException:
                shutil.rmtree(root, ignore_errors=True)
                raise
    except (ChemRefineError, OSError, ValueError, RuntimeError):
        raise ConfigError(
            "Choose a new checkout directory under a writable, unlinked parent."
        ) from None
