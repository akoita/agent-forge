"""Create the long-horizon task repository used for the #300 live run."""
import subprocess, sys
from pathlib import Path

root = Path(sys.argv[1])
root.mkdir(parents=True)
funcs = {
    "slugify": ('"Hello  World!"', '"hello-world"'),
    "title_case": ('"the lord of the rings"', '"The Lord of the Rings"'),
    "count_vowels": ('"Programming"', "3"),
    "is_palindrome": ('"A man, a plan, a canal: Panama"', "True"),
    "caesar": ('"abc xyz", 3', '"def abc"'),
    "rle_encode": ('"aaabccdddd"', '"a3b1c2d4"'),
    "rle_decode": ('"a3b1c2d4"', '"aaabccdddd"'),
    "wrap": ('"the quick brown fox jumps", 10', '["the quick", "brown fox", "jumps"]'),
    "roman": ("1994", '"MCMXCIV"'),
    "from_roman": ('"MCMXCIV"', "1994"),
}
stubs = "\n\n".join(f"def {n}(*args):\n    raise NotImplementedError\n" for n in funcs)
(root / "textkit.py").write_text('"""Small text utilities."""\n\n\n' + stubs)
tests = ["from textkit import *\n"]
for n, (arg, want) in funcs.items():
    tests.append(f"\ndef test_{n}():\n    assert {n}({arg}) == {want}\n")
(root / "tests").mkdir()
(root / "tests" / "test_textkit.py").write_text("".join(tests))
(root / "SPEC.md").write_text(
    "# textkit\n\nImplement every function in textkit.py. Rules:\n"
    "- slugify: lowercase, keep letters and digits, join words with single hyphens.\n"
    "- title_case: capitalize words, except 'a', 'an', 'the', 'of', 'and' unless first.\n"
    "- count_vowels: count a, e, i, o, u, case-insensitive.\n"
    "- is_palindrome: ignore case and anything not a letter or digit.\n"
    "- caesar(text, shift): shift lowercase letters, keep other characters.\n"
    "- rle_encode/rle_decode: run-length encoding as letter then count.\n"
    "- wrap(text, width): greedy word wrap, return the list of lines.\n"
    "- roman(n) and from_roman(s): standard Roman numerals 1..3999.\n"
)
(root / "done.md").write_text(
    "Every function in textkit.py is implemented as SPEC.md says, and the tests pass.\n"
    "check: python -m pytest -q tests\n"
)
for cmd in (["git", "init", "-q", "-b", "main"], ["git", "add", "."],
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"]):
    subprocess.run(cmd, cwd=root, check=True)
