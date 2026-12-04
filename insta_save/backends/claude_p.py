# insta_save/backends/claude_p.py
"""Headless `claude -p` enrich backend (AUTOMATED). Uses Claude Max via the claude CLI —
no API key. fill() reads tmp/enrich/{batch.json,prompt.txt}, runs `claude -p --output-format
json` with the prompt on STDIN (enrich prompts exceed argv limits), parses the envelope's
`result` text as JSON Lines, writes results.json. Mirrors api_anthropic's fill shape.

Spike-confirmed (2026-06-18): envelope text key is `result`; no fences in practice; claude -p
reads slide images by file path so the vision lane works with the same IMAGES:-path prompt
contract as claude-code -> VISION_CAPABLE=True. fill is lane-agnostic (prompt.txt carries the
image paths). Every call runs with no tools, or Read only for vision (see _run_claude_p). claude -p always runs from a clean cwd (no project CLAUDE.md); vision batches pass --add-dir for the slide-image dirs so the Read tool can access them without loading project context."""
import json
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from insta_save.backends.base import (Budgets, FillResult, parse_results_jsonl,
                                       parse_results_object, normalize_results)

log = logging.getLogger(__name__)

NAME = "claude-p"
AUTOMATED = True
VISION_CAPABLE = True
_TIMEOUT_S = 600
_INLINE_OVERRIDE = ("\n\nIMPORTANT: Do NOT write any files. Return ONLY the JSON result as "
                    "your reply — no prose, no explanation, no markdown code fences.")
_TEXT_OVERRIDE = "\n\nIMPORTANT: Do NOT write any files. Reply with the requested content only."


def batch_budgets(run_cfg) -> Budgets:
    return Budgets(char_budget=run_cfg.char_budget, max_items=run_cfg.max_items,
                   image_token_budget=run_cfg.image_token_budget)


def _cli_model(model: str) -> str:
    """Map the run-config model alias to a claude CLI --model value (sonnet/opus/haiku).
    run.json uses 'claude-sonnet'; the CLI wants 'sonnet'. Strip the 'claude-' prefix."""
    return model.removeprefix("claude-")


def _clean_cwd() -> str:
    """A stable empty dir OUTSIDE the repo tree so `claude -p` finds no project CLAUDE.md to
    auto-discover (~30k tokens of session/tasks/lessons context per call). The global
    ~/.claude/CLAUDE.md still loads; --bare would drop it too but forces API-key auth."""
    d = os.path.join(tempfile.gettempdir(), "isa-claude-cwd")
    os.makedirs(d, exist_ok=True)
    return d


def _run_claude_p(prompt: str, model: str, add_dirs=None, *, output="json") -> str:
    """Run the claude CLI headlessly; return the assistant's final text — the JSON array
    for output="json" (fences stripped defensively), or the raw reply text for
    output="text" (markdown-shaped replies, e.g. a distribute consolidation, where fence
    stripping would corrupt a trailing fenced JSON trailer). Prompt goes on stdin. ALWAYS
    runs from a clean cwd outside the repo so no project CLAUDE.md/skills/agents are
    auto-discovered (~30k+ tokens saved per call). The cwd is removed after the call
    (try/finally) so no scratch files linger; _clean_cwd() recreates it on the next call,
    keeping prompt-cache behaviour unchanged. `add_dirs` grants the Read tool access to
    extra directories WITHOUT loading project context — vision batches pass the
    slide-image dirs (Claude Code confines file reads to its workspace, so the image dirs
    must be explicitly allowed). The prompt carries untrusted Instagram text, so the call is
    locked to text: `--restricted` ignores the user's settings (their `auto` mode never
    applies) and drops Bash/WebFetch, `--strict-mcp-config` drops every connector, and
    `--tools` leaves nothing (text) or only Read (vision, confined to `add_dirs`).
    Raises RuntimeError on non-zero exit or error envelope."""
    if output not in ("json", "text"):
        raise ValueError(f"_run_claude_p: unknown output mode {output!r}")
    override = _INLINE_OVERRIDE if output == "json" else _TEXT_OVERRIDE
    cmd = [
        "claude",
        "-p",
        "--model",
        _cli_model(model),
        "--output-format",
        "json",
        "--restricted",
        "--strict-mcp-config",
        "--tools",
        "Read" if add_dirs else "",
    ]
    for d in add_dirs or []:
        cmd += ["--add-dir", d]
    cwd = _clean_cwd()
    try:
        proc = subprocess.run(
            cmd,
            input=prompt + override,
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_S,
            cwd=cwd,
        )
    finally:
        shutil.rmtree(cwd, ignore_errors=True)  # don't leave the scratch cwd behind
    envelope = None
    try:
        parsed = json.loads(proc.stdout)
        if isinstance(parsed, dict):
            envelope = parsed
    except (json.JSONDecodeError, ValueError):
        pass
    if envelope is None:
        # No JSON envelope on stdout (killed process, network drop): use exit code + stderr.
        raise RuntimeError(f"claude -p exited {proc.returncode}: {proc.stderr[:500]}")
    if proc.returncode != 0 or envelope.get("is_error"):
        # The CLI's real error text lives in the envelope's `result` (e.g. an expired-OAuth
        # 401), NOT stderr — stderr is empty on auth failure. Surface `result` so the caller's
        # is_terminal_error classifier sees the auth wording and stops instead of retrying.
        raise RuntimeError(f"claude -p error: {str(envelope.get('result') or envelope)[:500]}")
    text = envelope["result"]
    if output == "text":
        return text.strip()
    # spike showed no fences in practice; strip defensively (harmless if absent)
    return text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()


def propose_vocab(prompt: str, model: str) -> dict:
    """Draft a calibrate vocab (content_type/groups/cross_group dict) from the calibrate
    prompt via `claude -p`. The human reviews/locks it — this only produces the draft.
    Uses parse_results_object (not a bare json.loads): a real `claude -p` reply often wraps
    the object in prose/fences (e.g. 'here's the proposal: ```json …```'), so robust
    extraction is required. Raises ValueError if no JSON object can be parsed."""
    text = _run_claude_p(prompt, model)
    return parse_results_object(text)


def consolidate(prompt: str, model: str) -> str:
    """Raw response text for a distribute prompt.

    Deliberately unparsed: the reply is the stage's own JSON object (placement ops or table
    ops), not the enrich results shape, so parse_results_object would be wrong here. Uses text
    mode so nothing is stripped; the stage's kb_ops parsers recover a fenced reply."""
    return _run_claude_p(prompt, model, output="text")


def fill(env, run_cfg, enrich_dir) -> FillResult:
    d = Path(enrich_dir)
    batch = json.loads((d / "batch.json").read_text(encoding="utf-8"))
    items = batch["items"]
    prompt = (d / "prompt.txt").read_text(encoding="utf-8")
    # Vision batches: grant the Read tool access to the slide-image dirs (still a clean cwd,
    # so no project context loads). Text batches read no files -> no add_dirs (~30k lighter).
    add_dirs = sorted({os.path.dirname(p)
                       for it in items for p in (it.get("slide_images") or [])}) or None
    text = _run_claude_p(prompt, run_cfg.enrich.model, add_dirs=add_dirs)
    # v2.1 contract: one JSON object per reply line, though the reader reassembles a value
    # split across lines. A value the model mangled costs only its own item — the rest are
    # written and the caller retries just the missing ones.
    parsed, bad_chunks = parse_results_jsonl(text)
    results = normalize_results(parsed, items)
    # results.json stays a JSON ARRAY on disk so apply() is unchanged.
    (d / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
    if bad_chunks:
        # The log truncates, so keep the whole reply: without it the next occurrence is
        # undiagnosable (the 2026-09-30 batch losses could only be inferred from counts).
        (d / "raw_reply.txt").write_text(text, encoding="utf-8")
        log.warning(
            "claude-p fill: %d unparsed reply value(s) — first: %s — full reply kept at %s",
            len(bad_chunks),
            bad_chunks[0][:200],
            d / "raw_reply.txt",
        )
    log.info("claude-p fill: %d filled, %d failed", len(results), max(len(items) - len(results), 0))
    return FillResult(filled=len(results), failed=max(len(items) - len(results), 0),
                      unparsed=len(bad_chunks))
