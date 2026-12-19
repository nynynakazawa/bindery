#!/usr/bin/env python3
"""Stage-two merge helper for Bindery: ask any LLM CLI to merge two versions of a note.

Usage (as merge_command in <state-dir>/settings.json):

    ["python3", "/path/llm-merge.py", "{base}", "{local}", "{remote}", "{output}", "{path}",
     "--", "<cli>", "<arg>", ...]

Everything after "--" is the CLI to run. The prompt (with the three versions
inline) is appended as its last argument, and the CLI's standard output is
taken as the merged note. Examples of the part after "--":

    claude -p                 # Claude Code, print mode
    codex exec --skip-git-repo-check
                              # Codex, non-interactive; the flag is required
                              # because the CLI runs in a temporary directory,
                              # which Codex refuses as "Not inside a trusted directory"
    gemini -p                 # Gemini CLI
    ollama run llama3.1       # a local model through Ollama

Nothing here talks to a network by itself; whatever the CLI you name does with
the prompt is up to that CLI. With a cloud model, the full text of both
versions leaves this machine.

Exit status: 0 with the merged note written to {output}; 3 when the model
reports the versions contradict each other (Bindery keeps both versions);
the CLI's own status when it fails (its stderr is passed through, so a
"not logged in" message reaches Bindery's re-login notice).
"""

from __future__ import annotations

import pathlib
import subprocess
import sys

PROMPT = """You are merging two edited versions of the same Markdown note.
Combine every change from both versions into one note. Keep the YAML front
matter valid. Do not add commentary, explanations, or code fences.
If the two versions make claims that contradict each other and you cannot tell
which is right, output exactly the single line: BINDERY-CONFLICT

Note path: {path}

=== COMMON ANCESTOR ===
{base}
=== VERSION A ===
{local}
=== VERSION B ===
{remote}
=== END ===
Output only the merged note."""


def main(argv: list[str]) -> int:
    if "--" not in argv or argv.index("--") != 5 or len(argv) < 7:
        print("usage: llm-merge.py BASE LOCAL REMOTE OUTPUT PATH -- CLI [ARGS...]", file=sys.stderr)
        return 2
    base, local, remote, output, rel = argv[:5]
    command = argv[6:]
    read = lambda p: pathlib.Path(p).read_text(encoding="utf-8")  # noqa: E731
    prompt = PROMPT.format(path=rel, base=read(base), local=read(local), remote=read(remote))
    result = subprocess.run([*command, prompt], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        sys.stdout.write(result.stdout[-2000:])
        return result.returncode
    text = result.stdout.strip("\n")
    if text.strip() == "BINDERY-CONFLICT":
        print("the model reported contradicting versions", file=sys.stderr)
        return 3
    lines = text.splitlines()
    if len(lines) >= 2 and lines[0].startswith("```") and lines[-1].strip() == "```":
        text = "\n".join(lines[1:-1])
    pathlib.Path(output).write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
