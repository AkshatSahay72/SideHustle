# SIDEHUSTLE CORE — PERMISSIONS & SECURITY POLICY

## Autonomous Permissions (Allowed Without Prompting)
- Local research, internal analysis, summaries, scoring, memory retrieval.
- Approved workflows (including existing YouTube Shorts pipeline **only when all mandatory rights/originality/duplicate/policy gates pass**).
- Isolated tests and status reports.

## Explicit Approval Required
- Software installation (e.g., Ollama, Python packages, CLI tools).
- File deletion outside temporary pipeline cleanup.
- Destructive database migrations/drops.
- Spending money or connecting new external accounts.
- Sending external messages or publishing outside existing approved workflows.
- Modifying permissions or safety rules.

## Safeguards
- LLMs must never execute arbitrary shell commands without application-level validation.
- Never expose `.env` API keys (`GEMINI_API_KEY`, `GROQ_API`) or OAuth tokens (`token.json`, `client_secrets.json`) in logs or prompts.
- Preserve audit logs, SQLite backups, task timeouts, and emergency stop controls.
- **Vyro Isolation & Financial Guardrails:** Campaign data (`logs/vyro_pipeline.db`), output/source files (`output/vyro/`), and social account identities are strictly isolated from the personal YouTube channel (`akisidehustle@gmail.com`). Unauthorized scraping, bot submissions, artificial engagement, and unapproved payouts (`authorized_by_user=False`) are blocked by design.
- **Controlled Self-Development:** `CoreImprovementEngine` runs isolated `unittest` verification and records `rejected_rollback` on any failure; production modules are never silently overwritten.
