# Tests

## Offline test suite

```bash
python -m unittest discover -s tests -v
```

The suite covers:

- `.env` parsing, `${VAR}` expansion, optional references and secret redaction;
- server spec parsing, command allow-lists, path guards, remote URL policy and
  literal-secret rejection;
- built-in MCP catalogue uniqueness and secret hygiene;
- conversation persistence, confirmation policy and tool-name qualification;
- registry add/update/remove persistence;
- worker result, error and image helpers;
- Starlette `/health`, `/api/config`, `/api/tutorial`, `/api/servers` and index
  routes;
- shared SQL write guards and project placeholder substitution;
- Mermaid JavaScript syntax and catalogue shape via Node.js;
- release metadata and deterministic archive packaging.

## Node.js checks

```bash
node --check app/static/app.js
node --check servers/mermaid-mcp/src/catalog.js
node --input-type=module -e "import('./servers/mermaid-mcp/src/catalog.js').then(m => console.log(m.CATALOG.length))"
```

Full browser rendering of Mermaid templates requires installing the Mermaid
server's npm dependencies and Chromium. That network and browser setup is not
part of the offline unit suite; `start.sh` installs it when needed.

## Full verification

```bash
python verify.py --require-node
```

## Release and packaging tests

```bash
python -m unittest discover -s tests -p "test_release.py" -v
```

The archive test builds the package twice and asserts that the bytes and
SHA-256 checksum are identical.
