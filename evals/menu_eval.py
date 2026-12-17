"""Score an agent that routes from the server's source menu, on the same questions as `nectre-gate eval`.

Two steps, like a real session: pick a source from the menu, then an endpoint from that source's describe_source list.
Questions go in one batch per step. Needs the `claude` CLI, and makes two model calls on your account:

    python evals/menu_eval.py evals/routing.yaml [--db PATH] [--model sonnet]
"""

import argparse
import json
import re
import subprocess
import tempfile
from pathlib import Path

import yaml

from nectregate.registry import Registry
from nectregate.server import build_instructions


def ask(prompt: str, model: str) -> list[str]:
    # An empty folder, no tools and no MCP servers: the model sees only the prompt.
    with tempfile.TemporaryDirectory() as cwd:
        out = subprocess.run(["claude", "-p", "--model", model, "--tools", "", "--strict-mcp-config"], input=prompt,
                             capture_output=True, text=True, encoding="utf-8", cwd=cwd, check=True).stdout
    return json.loads(re.search(r"\[.*\]", out, re.S).group(0))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--db")
    ap.add_argument("--model", default="sonnet")
    args = ap.parse_args()
    cases = yaml.safe_load(Path(args.file).read_text(encoding="utf-8"))
    sources = {s.id: s for s in Registry(args.db).all()}
    tail = f"\n\nReply with only a JSON array of {len(cases)} strings, in order."

    questions = "\n".join(f"{i}. {c['question']}" for i, c in enumerate(cases, 1))
    picked = ask(f"{build_instructions(list(sources.values()))}\n\nFor each question, give the source id you would use, "
                 f"or \"none\".\n{questions}{tail}", args.model)
    blocks = []
    for i, (c, sid) in enumerate(zip(cases, picked, strict=True), 1):
        eps = sources[sid].endpoints if sid in sources else []
        blocks.append(f"{i}. {c['question']}\n" + "\n".join(f"   {sid}.{e.id}: {e.summary}" for e in eps))
    keys = ask("For each question, give the listed endpoint you would call, or \"none\".\n" + "\n".join(blocks) + tail,
               args.model)

    n = len(cases)
    misses = [{**c, "got": k} for c, k in zip(cases, keys, strict=True) if k != c["expect"]]
    right_source = sum(sid == c["expect"].split(".")[0] for c, sid in zip(cases, picked))
    print(json.dumps({"mode": f"menu ({args.model})", "cases": n, "sources": len(sources), "source_top1": right_source / n,
                      "top1": 1 - len(misses) / n, "misses": misses}, indent=2))


if __name__ == "__main__":
    main()
