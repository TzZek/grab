"""Topic tagging via a decision model (Jev / Kev compatible /v1/systemone API).

Decision models return a calibrated probability per typed question instead
of free text, so tagging against a fixed taxonomy becomes one request with
a yes/no question per tag plus one choice question for the primary topic.
No regex parsing, no invented tags, and a threshold the user can tune.

Works with:
  Kev   (local)  ollama pull kev:9b-q8_0 (Ollama 0.40.4 or later), or Kev's own server
  Jev   (cloud)  https://api.typesafe.ai  with tags_api_key set

Run directly: python -m grab.tags transcript.txt --taxonomy "security, ai, devops"
"""

from __future__ import annotations

import json

import httpx

from grab import log, vlog

# Kev-0.8B/4B/9B are validated to 8k tokens of state; past that accuracy
# drops measurably. ~3.5 chars/token leaves headroom for the context block.
DEFAULT_MAX_CHARS = 26000
DEFAULT_TIMEOUT = 120.0
DEFAULT_API_BASE = "http://localhost:11434"  # Ollama
DEFAULT_MODEL = "kev:9b-q8_0"
# Without a way out the model has to name a topic for a cooking video too.
NO_TOPIC = "none of these"


class DecisionError(RuntimeError):
    """The decision endpoint could not be reached or returned junk."""


def parse_taxonomy(taxonomy: str | list[str]) -> list[str]:
    if isinstance(taxonomy, str):
        items = taxonomy.split(",")
    else:
        items = list(taxonomy)
    seen: set[str] = set()
    out = []
    for raw in items:
        tag = raw.strip().lower().strip("#")
        if tag and tag not in seen:
            seen.add(tag)
            out.append(tag)
    return out


def _tag_question(tag: str) -> str:
    topic = tag.replace("-", " ").replace("_", " ")
    return f"Is a substantial part of this content about {topic}?"


def build_request(text: str, taxonomy: list[str], model: str, context: str = "",
                  max_chars: int = DEFAULT_MAX_CHARS) -> dict:
    """Assemble the /v1/systemone body for a taxonomy tagging decision."""
    state = (context + text)[:max_chars]
    questions: dict[str, dict] = {
        f"tag:{tag}": {"type": "noul", "instructions": _tag_question(tag)} for tag in taxonomy
    }
    if len(taxonomy) >= 2:
        questions["primary"] = {
            "type": "choice",
            "instructions": "Which single topic best describes the main subject of this content?",
            "criteria": {**{tag: None for tag in taxonomy}, NO_TOPIC: "The content is about something else"},
        }
    return {"state": state, "model": model, "questions": questions}


def pick_tags(answers: dict, taxonomy: list[str], threshold: float, max_tags: int) -> list[str]:
    """Turn per-question probabilities into an ordered tag list.

    The primary topic always makes the cut, also when its yes/no fell under
    the threshold. Content that fits none of the topics gets no tags.
    """
    scored: list[tuple[str, float]] = []
    for tag in taxonomy:
        ans = answers.get(f"tag:{tag}") or {}
        p = ans.get("noul")
        if isinstance(p, (int, float)):
            scored.append((tag, float(p)))
    primary = (answers.get("primary") or {}).get("choice")

    chosen = [t for t, p in sorted(scored, key=lambda x: -x[1]) if p >= threshold]
    if primary in taxonomy and primary not in chosen:
        chosen.insert(0, primary)
    vlog("decision tags: " + ", ".join(f"{t}={p:.2f}" for t, p in sorted(scored, key=lambda x: -x[1])[:8])
         + (f" primary={primary}" if primary else ""))
    return chosen[:max_tags]


def decide_tags(text: str, taxonomy: str | list[str], api_base: str = "",
                model: str = "", api_key: str = "", threshold: float = 0.5,
                max_tags: int = 5, context: str = "",
                max_chars: int = DEFAULT_MAX_CHARS) -> list[str]:
    """Tag `text` against `taxonomy` with a decision model. Raises DecisionError."""
    tags = parse_taxonomy(taxonomy)
    if not tags:
        return []
    base = (api_base or DEFAULT_API_BASE).rstrip("/")
    model = model or DEFAULT_MODEL
    body = build_request(text, tags, model, context=context, max_chars=max_chars)
    headers = {"content-type": "application/json"}
    if api_key:
        headers["authorization"] = f"Bearer {api_key}"

    log(f"tagging with decision model ({base}, {model}, {len(tags)} tags)...")
    try:
        resp = httpx.post(f"{base}/v1/systemone", json=body, headers=headers, timeout=DEFAULT_TIMEOUT)
    except httpx.HTTPError as e:
        raise DecisionError(f"request failed: {e}") from e
    if resp.status_code != 200:
        raise DecisionError(f"HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        answers = resp.json().get("answers") or {}
    except ValueError as e:
        raise DecisionError("response was not JSON") from e
    if not answers:
        raise DecisionError("response had no answers")
    return pick_tags(answers, tags, threshold, max_tags)


def main() -> None:
    import argparse
    from pathlib import Path

    from grab.config import load as load_config
    config = load_config()
    parser = argparse.ArgumentParser(prog="grab-tags", description="Tag a text file with a decision model")
    parser.add_argument("input", help="Text/transcript file")
    parser.add_argument("--taxonomy", default=config.get("auto_tags_taxonomy", ""), help="Comma-separated tag list")
    parser.add_argument("--api-base", default=config.get("tags_api_base", ""), help="Jev/Kev endpoint base URL")
    parser.add_argument("--model", default=config.get("tags_model", ""), help="Model name")
    parser.add_argument("--threshold", type=float, default=float(config.get("tags_threshold", "0.5")))
    args = parser.parse_args()

    content = Path(args.input).read_text()
    if args.input.endswith(".json"):
        try:
            content = json.loads(content).get("text", content)
        except ValueError:
            pass
    tags = decide_tags(content, args.taxonomy, api_base=args.api_base, model=args.model,
                       api_key=config.get("tags_api_key", ""), threshold=args.threshold)
    print(json.dumps({"tags": tags}, indent=2))


if __name__ == "__main__":
    main()
