# Security

## Reporting

Please report security issues privately through GitHub's "Report a vulnerability" (Security tab), not in a public issue.

## Controls in this repository

| Area | Control |
|---|---|
| Secrets | No secrets are needed for the demo. `.env` and `.streamlit/secrets.toml` are git-ignored; only `.env.example` (no values) is committed. |
| Secret scanning | gitleaks pre-commit hook (`.pre-commit-config.yaml`) and gitleaks in CI. Keep GitHub push protection on. |
| Dependencies | Versions are pinned in `requirements.txt`. Dependabot is configured. CI runs `pip-audit`. |
| Static analysis | CI runs `bandit` on the source. |
| Uploads | Streamlit limits uploads to 5 MB and PDF type. Only the base file name is kept, written to a fresh temp folder. Text is read with `pypdf`; the PDF is never executed. |
| SQL | All queries with user data use bound parameters. |
| LLM | The model only extracts fields and rewrites tone. It cannot approve, pay or send. A fact guard rejects rewrites that change IDs or amounts. Extraction output is validated against a JSON schema. |
| Container | Runs as a non-root user. |
| Data | All data is synthetic. Do not load real supplier or company documents into a public deployment. |

## If a secret leaks

1. Rotate (revoke) the secret first.
2. Then remove it from git history, and force-push.
