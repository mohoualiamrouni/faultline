"""Prompt loader (SPEC 6.3).

A prompt is one YAML file, `prompts/<agent>/<name>.yaml`, whose `id` is `<agent>/<name>`. Loading
validates every field, compiles both templates, and resolves `output_model` to a pydantic model
under `faultline.`, so a broken prompt fails at load (and in CI) rather than on the first call.

`content_hash` is the SHA-256 of the canonical JSON of all fields. The gateway puts `id`, `version`
and `content_hash` on every span and call record, so a regression traces back to a prompt change
even when someone edits a prompt and forgets to bump its version.

Templates render in a Jinja2 sandbox with strict undefined: a missing variable is an error, never an
empty string. Variable values are inserted as text and never evaluated as template code, so
telemetry that looks like `{{ ... }}` stays inert. Sanitizing and wrapping untrusted values as data
(CLAUDE.md rule 5) is the caller's job; the loader only guarantees they cannot reach the template.
"""

import hashlib
import importlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import yaml
from jinja2 import StrictUndefined, Template, TemplateError, meta
from jinja2.sandbox import ImmutableSandboxedEnvironment
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from faultline.config.models import TierName
from faultline.domain.errors import PromptError
from faultline.llm.types import open_schema_parts

DEFAULT_PROMPTS_DIR = Path("prompts")
PROMPT_SUFFIX = ".yaml"

# semver.org 2.0.0, without the optional leading "v".
_SEMVER = (
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
)
_PROMPT_ID = r"^[a-z][a-z0-9_]*/[a-z][a-z0-9_]*$"
_OUTPUT_MODEL = r"^faultline(\.[A-Za-z][A-Za-z0-9_]*)+$"

# Prompts are plain text for a model, not HTML: escaping would corrupt quotes and angle brackets.
# Immutable: a template cannot mutate the objects it is given (`{{ items.append(1) }}`).
_ENV = ImmutableSandboxedEnvironment(
    undefined=StrictUndefined,
    autoescape=False,
    keep_trailing_newline=True,
    trim_blocks=True,
    lstrip_blocks=True,
)


class PromptSpec(BaseModel):
    """The fields of a prompt file, exactly as SPEC 6.3 lists them."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=_PROMPT_ID)]
    version: Annotated[str, Field(pattern=_SEMVER)]
    model_tier: TierName
    system: Annotated[str, Field(min_length=1)]
    user: Annotated[str, Field(min_length=1)]
    output_model: Annotated[str, Field(pattern=_OUTPUT_MODEL)]
    notes: str


@dataclass(frozen=True)
class RenderedPrompt:
    system: str
    user: str


@dataclass(frozen=True)
class Prompt:
    """A validated prompt with its compiled templates and resolved output model."""

    spec: PromptSpec
    content_hash: str
    output_model: type[BaseModel]
    variables: frozenset[str]  # every variable the two templates reference
    _system: Template
    _user: Template

    @property
    def id(self) -> str:
        return self.spec.id

    @property
    def version(self) -> str:
        return self.spec.version

    @property
    def model_tier(self) -> TierName:
        return self.spec.model_tier

    def render(self, variables: Mapping[str, object]) -> RenderedPrompt:
        """Render both templates. The variables must be exactly the ones the templates use."""
        if missing := sorted(self.variables - variables.keys()):
            raise PromptError(f"prompt {self.id}: missing variables {missing}")
        if unused := sorted(variables.keys() - self.variables):
            raise PromptError(f"prompt {self.id}: unused variables {unused}")
        try:
            return RenderedPrompt(
                system=self._system.render(variables), user=self._user.render(variables)
            )
        except (TemplateError, TypeError, ValueError, ArithmeticError, LookupError) as error:
            # Class name only: Jinja messages can quote a key or value taken from a variable.
            raise PromptError(
                f"prompt {self.id} failed to render: {type(error).__name__}"
            ) from error


def content_hash(spec: PromptSpec) -> str:
    """SHA-256 hex digest of the canonical JSON of every field. Pure."""
    canonical = json.dumps(
        spec.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_prompt(prompt_id: str, root: Path = DEFAULT_PROMPTS_DIR) -> Prompt:
    """Load prompt `<agent>/<name>` from `root`."""
    if not re.fullmatch(_PROMPT_ID, prompt_id):
        raise PromptError(f"invalid prompt id {prompt_id!r}: expected <agent>/<name>")
    return load_prompt_file(root / f"{prompt_id}{PROMPT_SUFFIX}", root)


def load_all_prompts(root: Path = DEFAULT_PROMPTS_DIR) -> dict[str, Prompt]:
    """Load every prompt under `root`, keyed by id."""
    if not root.is_dir():
        raise PromptError(f"prompts directory not found: {root}")
    prompts = (load_prompt_file(path, root) for path in sorted(root.rglob(f"*{PROMPT_SUFFIX}")))
    return {prompt.id: prompt for prompt in prompts}


def load_prompt_file(path: Path, root: Path) -> Prompt:
    """Load one prompt file. Its `id` must match its path relative to `root`."""
    # A symlink could point at `.env` or another secret file (CLAUDE.md rule 10).
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise PromptError(f"{path}: prompt files must be regular files inside {root}")
    spec = _parse_spec(path)
    expected_id = path.relative_to(root).with_suffix("").as_posix()
    if spec.id != expected_id:
        raise PromptError(f"{path}: id {spec.id!r} does not match its path {expected_id!r}")
    system, system_vars = _compile(spec.system, f"{spec.id}.system")
    user, user_vars = _compile(spec.user, f"{spec.id}.user")
    return Prompt(
        spec=spec,
        content_hash=content_hash(spec),
        output_model=resolve_output_model(spec.output_model),
        variables=frozenset(system_vars | user_vars),
        _system=system,
        _user=user,
    )


def resolve_output_model(import_path: str) -> type[BaseModel]:
    """Import `faultline.<module>.<Model>` and check it is a pydantic model that forbids extras and
    whose schema has no open part (an open map or an untyped value, ADR 0003)."""
    if not re.fullmatch(_OUTPUT_MODEL, import_path):
        raise PromptError(f"output_model must be a dotted path under faultline.: {import_path!r}")
    module_name, _, attribute = import_path.rpartition(".")
    try:
        module = importlib.import_module(module_name)
    except ImportError as error:
        raise PromptError(f"output_model module not found: {module_name}") from error
    model = getattr(module, attribute, None)
    if not (isinstance(model, type) and issubclass(model, BaseModel)):
        raise PromptError(f"output_model is not a pydantic model: {import_path}")
    if model.model_config.get("extra") != "forbid":
        raise PromptError(f"output_model must forbid extra fields: {import_path}")
    if open_parts := open_schema_parts(model.model_json_schema()):
        raise PromptError(
            f"output_model has parts a model cannot be constrained to write: {import_path} "
            f"{open_parts} (ADR 0003: code fills maps after validation)"
        )
    return model


def _parse_spec(path: Path) -> PromptSpec:
    try:
        with path.open(encoding="utf-8") as handle:
            raw: Any = yaml.safe_load(handle)
    except FileNotFoundError as error:
        raise PromptError(f"prompt file not found: {path}") from error
    except yaml.YAMLError as error:
        # Problem and position only: PyYAML's full message quotes the offending line.
        raise PromptError(f"invalid YAML in {path}: {_describe_yaml_error(error)}") from error
    if not isinstance(raw, dict):
        raise PromptError(f"{path}: a prompt file must be a mapping")
    try:
        return PromptSpec.model_validate(raw)
    except ValidationError as error:
        # Field paths and messages only, never the offending input values.
        problems = "; ".join(
            f"{'.'.join(str(part) for part in detail['loc'])}: {detail['msg']}"
            for detail in error.errors(
                include_url=False, include_input=False, include_context=False
            )
        )
        raise PromptError(f"invalid prompt {path}: {problems}") from error


def _compile(source: str, name: str) -> tuple[Template, set[str]]:
    try:
        variables = meta.find_undeclared_variables(_ENV.parse(source))
        return _ENV.from_string(source), variables
    except TemplateError as error:
        raise PromptError(f"template {name} does not compile: {error.message}") from error


def _describe_yaml_error(error: yaml.YAMLError) -> str:
    if isinstance(error, yaml.MarkedYAMLError) and error.problem_mark is not None:
        mark = error.problem_mark
        return f"{error.problem} at line {mark.line + 1}, column {mark.column + 1}"
    return type(error).__name__
