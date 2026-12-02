# Contributing

Thanks for helping. Bugs and ideas go to [Issues](https://github.com/pereradrian/fauxx-py/issues);
security problems go to [SECURITY.md](SECURITY.md), not to a public issue.

## Setup

```sh
pip install -e .[dev]
fauxx-py install-browser
pytest
fauxx-py run --data ./data     # dashboard on http://127.0.0.1:8765/
```

## Scope

fauxx-py follows [Fauxx](https://github.com/digital-grease/fauxx). Behaviour changes that Fauxx does not
have should be discussed in an issue first. Two things are out of scope for good: anything that hides
automation or defeats bot detection, and anything that clicks ads or targets other people's data.

## Using AI

AI tools are welcome. You are the author of what you submit, whatever wrote it. These rules follow the
4Ds of the [AI Fluency framework](https://academy.claude.com/collections/ai-fluency), by Rick Dakan and
Joseph Feller with Anthropic; [AGENTS.md](AGENTS.md) has the version for the tools themselves.

- **Delegation.** Decide what to hand over. Tests, docstrings, refactors and syncing data from Fauxx are
  good candidates. Safety gates, defaults, new dependencies and anything about releases need a person
  to decide.
- **Description.** Point the tool to `AGENTS.md` and say what the goal is, who it is for and what must
  not change.
- **Discernment.** Polished output deserves more checking, not less. Compare behaviour with Fauxx's own
  source, run the tests, and remeasure any number before quoting it.
- **Diligence.** Say in the pull request when AI wrote a substantial part and how you checked it. Never
  paste secrets, private data or an undisclosed vulnerability into a tool, and make sure the code is
  compatible with the AGPL-3.0 license.

## Commits

[Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `test:`...),
small and atomic. Add an entry to `CHANGELOG.md` under *Unreleased*.
