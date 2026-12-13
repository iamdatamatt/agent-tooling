# Security Policy

## Reporting a Vulnerability

Please report security vulnerabilities privately via GitHub's **Private Vulnerability Reporting** ("Report a vulnerability" under the **Security** tab) rather than opening a public issue.

I will acknowledge reports within 72 hours and coordinate a fix before any public disclosure.

## Secret Handling

- Never commit `.env`, `manifest.local.yaml`, OAuth token files, or client secret JSON files.
- Local MCP servers read credentials at runtime from gitignored files on disk and never write secrets into harness configuration files.
