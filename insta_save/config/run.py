"""Run configuration — how a single invocation behaves."""

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

VALID_MODES = {"first-time", "incremental"}
VALID_BACKENDS = {"local", "api", "claude-code", "cowork", "claude-p"}
VALID_OCR_MODES = {"none", "rapidocr"}
VALID_TITLE_MODES = {"template", "llm"}
VALID_API_MODES = {"sync", "batches"}

_DEFAULT_RUN = Path("config") / "run.json"


@dataclass(frozen=True)
class EnrichConfig:
    backend: str
    model: str
    effort: str
    api_mode: str = "sync"


@dataclass(frozen=True)
class DistributeConfig:
    backend: str
    model: str
    # Pages that hold only the user's own material, and the ids of user tables the table pass
    # may widen. Both are knowledge-only; the meals stage shares the dataclass and leaves them
    # empty.
    refuse_pages: tuple = ()
    widen_tables: tuple = ()


@dataclass(frozen=True)
class RouteConfig:
    # The boundary check itself is not here: it runs only with `isa run --stage route
    # --boundary-check`, so the sequencer can never run it unattended.
    model: str = "claude-sonnet"
    batch_size: int = 25


@dataclass(frozen=True)
class ExtractConfig:
    transcript_model: str
    transcript_vad: bool
    ocr_mode: str


@dataclass(frozen=True)
class RunConfig:
    mode: str
    enrich: EnrichConfig
    extract: ExtractConfig
    max_items: int | None
    char_budget: int
    image_token_budget: int
    guardrails_max_items_per_run: int | None
    guardrails_max_spend_usd: float | None
    deterministic_title_mode: str = "template"
    output_language: str = "english"
    distribute: DistributeConfig = field(
        default_factory=lambda: DistributeConfig("claude-p", "claude-sonnet"))
    # Same shape as the knowledge block, so the type is reused rather than cloned. Absent from
    # run.json means "whatever knowledge uses" - both are attended claude-p stages.
    recipe: DistributeConfig = field(
        default_factory=lambda: DistributeConfig("claude-p", "claude-sonnet")
    )
    intel: DistributeConfig = field(
        default_factory=lambda: DistributeConfig("claude-p", "claude-sonnet")
    )
    route: RouteConfig = field(default_factory=RouteConfig)


RENAMED_RUN_BLOCKS = {"distribute": "knowledge", "recipe": "meals", "intel": "research"}


def _require(value, valid, label):
    if value not in valid:
        raise ValueError(f"run config: invalid {label} {value!r}; expected one of {sorted(valid)}")
    return value


def load_run_config(path=_DEFAULT_RUN) -> RunConfig:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(
            f"Run config not found: {p} — run `isa run --mode first-time` to seed it")
    data = json.loads(p.read_text(encoding="utf-8"))
    for old, new in RENAMED_RUN_BLOCKS.items():
        if old in data:
            raise ValueError(f"{p}: the '{old}' block was renamed '{new}' — rename it")

    mode = _require(data.get("mode", "incremental"), VALID_MODES, "mode")
    enrich_raw = data.get("enrich", {})
    enrich = EnrichConfig(
        backend=_require(enrich_raw.get("backend", "local"), VALID_BACKENDS, "enrich.backend"),
        model=enrich_raw.get("model", "qwen2.5:7b"),
        effort=enrich_raw.get("effort", "medium"),
        api_mode=_require(enrich_raw.get("api_mode", "sync"), VALID_API_MODES, "enrich.api_mode"),
    )
    extract_raw = data.get("extract", {})
    transcript_raw = extract_raw.get("transcript", {})
    ocr_raw = extract_raw.get("ocr", {})
    extract = ExtractConfig(
        transcript_model=transcript_raw.get("model", "base"),
        transcript_vad=bool(transcript_raw.get("vad", True)),
        ocr_mode=_require(ocr_raw.get("mode", "rapidocr"), VALID_OCR_MODES, "extract.ocr.mode"),
    )
    batch = data.get("batch", {})
    guard = data.get("guardrails", {})
    det_raw = data.get("deterministic", {})
    title_mode = _require(det_raw.get("title_mode", "template"), VALID_TITLE_MODES,
                          "deterministic.title_mode")
    output_language = data.get("output_language", "english")
    dist_raw = data.get("knowledge", {})
    distribute = DistributeConfig(
        backend=_require(dist_raw.get("backend", "claude-p"), VALID_BACKENDS, "knowledge.backend"),
        model=dist_raw.get("model", "claude-sonnet"),
        refuse_pages=tuple(dist_raw.get("refuse_pages", [])),
        widen_tables=tuple(dist_raw.get("widen_tables", [])),
    )
    rec_raw = data.get("meals", dist_raw)
    recipe = DistributeConfig(
        backend=_require(
            rec_raw.get("backend", distribute.backend), VALID_BACKENDS, "meals.backend"
        ),
        model=rec_raw.get("model", distribute.model),
    )
    intel_raw = data.get("research", dist_raw)
    intel = DistributeConfig(
        backend=_require(
            intel_raw.get("backend", distribute.backend), VALID_BACKENDS, "research.backend"
        ),
        model=intel_raw.get("model", distribute.model),
    )
    route_raw = data.get("route", {})
    if "boundary_check" in route_raw:
        print(
            f"{p}: route.boundary_check is ignored — the check runs only with "
            "`isa run --stage route --boundary-check`",
            file=sys.stderr,
        )
    route = RouteConfig(
        model=route_raw.get("model", distribute.model),
        batch_size=int(route_raw.get("batch_size", 25)),
    )
    return RunConfig(
        mode=mode,
        enrich=enrich,
        extract=extract,
        max_items=batch.get("max_items"),
        char_budget=int(batch.get("max_char_budget", 80000)),
        image_token_budget=int(batch.get("max_image_tokens", 120000)),
        guardrails_max_items_per_run=guard.get("max_items_per_run"),
        guardrails_max_spend_usd=guard.get("max_spend_usd"),
        deterministic_title_mode=title_mode,
        output_language=output_language,
        distribute=distribute,
        recipe=recipe,
        intel=intel,
        route=route,
    )
