# Repository instructions

Use [AGENTS.md](../AGENTS.md) as the canonical collaboration guide for this
Financial Daily repository. Read the scoped `AGENTS.md` in the module being edited.
Start with the [documentation index](../docs/README.md) for product architecture,
local development, migrations and deployment.

- The product runs through `prism_ext.server:app`; Gateway embeds the agent runtime.
- Product accounts, preferences and business data use MySQL `fin_daily_agent`.
  Native run/checkpoint storage remains separate; do not add SQLite account fallbacks.
- The product UI is the sibling Vue `news-report-agent-web` repository. The in-repository
  `frontend` directory is the preserved framework UI.
- Keep credentials and platform tokens out of source, documentation and logs.
- Validate documentation paths and links; documentation-only changes do not
  require live searches, credit deductions or rebuilding deployed services.
