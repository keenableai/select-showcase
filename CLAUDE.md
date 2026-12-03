# CLAUDE.md

Public collection of SELECT reports with their agent trajectories,
published to GitHub Pages.

## Commands

```bash
uv sync                                # install dependencies
uv run python scripts/build_site.py   # build the site into _site/
uv run python scripts/pin_reports.py  # pin every report (needs KEENABLE_STAFF_TOKEN)
uv run pytest                         # tests
```

## Layout

- `reports/<slug>/`: source data, one directory per report: `report.html`,
  `trajectory.json`, `meta.json`, `result_sets/*.json` (Git LFS),
  `preview.png`.
- `site_assets/`: brand fonts and logos the site pages use.
- `scripts/build_site.py`: the site generator. Fire CLI.
- `scripts/pin_reports.py`: pins every report on SELECT so its link never
  expires. Fire CLI.
- `_site/`: build output. Never commit it.
- `.github/workflows/deploy-pages.yaml`: builds and deploys the site to
  GitHub Pages on every push to main.

## Adding a report

1. Fetch the data and render the preview with the showcase scripts in the
   internal WebQL repository (`scripts/showcase/fetch_report.py` and
   `render_preview.py`), run from this directory.
2. Commit the new `reports/<slug>/` directory. CI builds and deploys.
3. Pin it, or the link ends 90 days after its last view:
   `read -rs KEENABLE_STAFF_TOKEN && export KEENABLE_STAFF_TOKEN` (paste,
   Enter; keeps it out of shell history), then
   `uv run python scripts/pin_reports.py --only <slug>`.
   The token is the access token (JWT) of a signed-in staff account; it
   lasts about an hour. An API key does not work. Pinning is idempotent, so
   running it without `--only` pins anything missed. `--dry_run` sends nothing.

## Rules

- This repo is public. Data under `reports/` must stay free of internal
  identifiers; `meta.json` carries only the report URL, title fields, the
  question, and timestamps.
- Do not hand-edit data under `reports/`; refetch it instead.
- `result_sets/*.json` go through Git LFS (`.gitattributes`).
- Never commit, print or paste the staff token anywhere.
