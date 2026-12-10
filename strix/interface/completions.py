"""Shell completion scripts and candidates for the Senko CLI."""

from __future__ import annotations

import sys
from typing import Any

from strix.interface.terminal_text import has_terminal_control, sanitize_terminal_text


_ROOT_COMMANDS = ("serve", "auth", "view", "completions", "completion")


def run_completions(argv: list[str]) -> int:
    """Print a shell integration script or hidden completion candidates."""
    if argv and argv[0] == "--candidates":
        for candidate in completion_candidates(argv[1:]):
            sys.stdout.write(candidate + "\n")
        return 0
    if not argv or argv[0] in ("-h", "--help", "help"):
        sys.stdout.write(
            "Usage: senko completions <zsh|bash|fish>\n\n"
            "Enable tab completion for the current shell:\n"
            "  zsh:  source <(senko completions zsh)\n"
            "  bash: source <(senko completions bash)\n"
            "  fish: senko completions fish | source\n"
        )
        return 0
    shell = argv[0].lower()
    scripts = {"zsh": _zsh_script, "bash": _bash_script, "fish": _fish_script}
    generator = scripts.get(shell)
    if generator is None:
        sys.stderr.write(
            f"Unknown shell: {sanitize_terminal_text(shell)}. Choose zsh, bash, or fish.\n"
        )
        return 2
    sys.stdout.write(generator())
    return 0


def completion_candidates(words: list[str]) -> list[str]:
    """Return candidates for words after the ``senko`` executable."""
    prior, current = (words[:-1], words[-1]) if words else ([], "")
    candidates = _matching(_ROOT_COMMANDS, current) if not prior else []
    # The line-oriented shell protocol cannot represent these names safely.
    return [candidate for candidate in candidates if not has_terminal_control(candidate)]


def _matching(candidates: Any, prefix: str) -> list[str]:
    return sorted({str(candidate) for candidate in candidates if str(candidate).startswith(prefix)})


def _zsh_script() -> str:
    return r"""#compdef senko
_senko() {
  local -a candidates
  candidates=("${(@f)$($words[1] completions --candidates "${words[@]:2}")}")
  _describe 'senko' candidates
}
compdef _senko senko
"""


def _bash_script() -> str:
    return r"""_senko_completion() {
  local -a candidates
  local candidate
  while IFS= read -r candidate; do
    candidates+=("$candidate")
  done < <(senko completions --candidates "${COMP_WORDS[@]:1:$COMP_CWORD}")
  COMPREPLY=("${candidates[@]}")
}
complete -F _senko_completion senko
"""


def _fish_script() -> str:
    return r"""function __senko_candidates
  set -l words (commandline -opc)
  set -e words[1]
  command senko completions --candidates $words (commandline -ct)
end
complete -c senko -f -a '(__senko_candidates)'
"""
