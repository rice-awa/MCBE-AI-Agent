# Reporting a security vulnerability

Use [Report a vulnerability](https://github.com/rice-awa/MCBE-AI-Agent/security/advisories/new) to contact the maintainers privately. If the form is unavailable, open a public issue asking for a private contact channel. Keep all vulnerability details private.

Include the affected version, your environment, the potential impact, and the minimum steps to reproduce the issue. Replace player information with test data. Never include real passwords, API keys, tokens, full configuration files, or raw audit records.

## If credentials have been exposed

- **Provider API key** — Revoke the exposed key in the provider’s console immediately and generate a replacement.
- **Game login credentials** — Stop the server, change the login password and `SECRET_KEY`, then restart the server and ask players to sign in again.
