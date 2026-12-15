# Security

Vertex Agent Interface is designed as a local single-user application. It does
not provide user authentication or multi-tenant isolation.

## Defaults

- The server binds to `127.0.0.1:8700` by default. Changing `CHAT_HOST` exposes
  the chat, tool registry, files and credential-backed MCP servers to the
  network. Do not bind to a public interface without an authenticating proxy.
- `CHAT_ALLOWED_HOSTS` restricts accepted Host headers because loopback services
  are reachable from browser pages on the same machine.
- Server commands are restricted to a known launcher allow-list or absolute
  paths inside this repository. User-added directory arguments must stay inside
  the configured workspace.
- Remote MCP servers must use HTTPS, except loopback HTTP.
- Secrets belong in `.env` as `${NAME}` references, never in server specs. The
  browser receives variable names and resolution state; responses and captured
  stderr are redacted before leaving the process.
- Tool calls that appear destructive are confirmed before execution unless the
  server policy is changed explicitly.
- Upload no confidential data to a public deployment; there are no accounts,
  rate limits or audit logs.

## Reporting

Report security issues privately through GitHub vulnerability reporting:
<https://github.com/MmuradC/Google-Vertex-AI/security/advisories/new>.
