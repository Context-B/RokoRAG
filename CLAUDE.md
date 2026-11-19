# Code & Test Documentation Standards

## Core Principle
Never generate unexplained code or tests. Code shows *how* something runs; documentation must explain *where* it fits in the system and *why* it exists.

## Python Module & Function Rules
- **Module Header:** Every `.py` file MUST begin with a docstring summarizing:
  1. The module's role in the overall architecture.
  2. Primary entry points (functions/classes callers should actually use).
  3. External side effects (network calls, DB writes, file I/O, environment mutations).
- **Functions & Classes:** Every public function/class and any non-trivial private helper MUST include a docstring stating its intent, expected input/output data shapes, and non-obvious edge cases or invariants.
- **Inline Comments:** Do not narrate syntax (`# increment counter`). DO explain every magic number, timeout, retry, regex, or workaround with the real-world constraint behind it.

## Pytest & Testing Rules
- **No Mystery Tests:** Every `test_*` function MUST start with a `"""GIVEN / WHEN / THEN"""` docstring explaining the specific business rule, invariant, or regression it verifies.
- **Behavior Over Mechanics:** Test observable outputs and state changes. Do not write tests that merely mock internal calls without verifying a real outcome.


## Git Commit Message Rules

When generating commit messages or running `git commit`, write for a maintainer reading the history two years from now—not a diff parser.

### Core Rule
Describe **what problem was solved, what capability was added, or what behavior changed**, and **why**. Never summarize the syntax diff (e.g., do not write "Updated foo.py to add helper function and modified tests").

### Format
1. **Subject Line (max 72 chars):** Imperative mood stating the outcome (`<type>: <observable outcome>`), such as `feat:`, `fix:`, `refactor:`, `perf:`, or `test:`.
   - *Bad:* `fix: check for None before calling .strip() in parser.py`
   - *Good:* `fix: prevent crash when upstream payload omits optional description`
2. **Body (required for any non-trivial change):** Leave one blank line after the subject and cover three bullets:
   - **Problem / Context:** What was broken, missing, or suboptimal before this change.
   - **Accomplishment:** What the system now does differently (the behavioral outcome).
   - **Verification:** How the tests or checks prove the requirement is met.

### Prohibited Patterns
- Do NOT list modified filenames or function names unless they are part of a public API breaking change.
- Do NOT use vague filler like "update logic," "clean up code," "fix bugs," or "address review comments."

