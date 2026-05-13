# templates/

Seeded into per-thread workspaces by `auto_research/workspace.py`.

- `domain-profile-econ.md` — economics field profile (journals, datasets, researchers, colors)
- `domain-profile-polisci.md` — political science profile
- `project-claude-md.md` — per-workspace `CLAUDE.md` with `{project_name}`, `{author}`, `{institution}` slots

Substitution uses Python `str.format(**fields)` — no Jinja.
