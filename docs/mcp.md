# Markweave MCP server

Install on Linux or macOS with Python 3.14 and `uv`. Use a Markweave service with scoped API tokens.

```bash
uv tool install 'markweave[mcp]'
markweave profile set --profile automation --url https://markweave.example
```

Create a token in the service's **API tokens** settings. Grant `conversions` for submission,
status, cancellation, limits, and downloads. Grant `templates:read` for template listing.
The tool list reflects the token's effective scopes when the process starts.
The server reports the Markweave version in its MCP handshake.

Provide the token through `MARKWEAVE_API_TOKEN`, an owner-only file with `--token-file PATH`
before `mcp`, or a private CLI profile. Markweave tries those sources in that order. To save a
token to the profile, use `markweave --token-file PATH profile set --profile automation
--url https://markweave.example --save-token`. Keep credentials outside tool-accessible
directories and client configuration files.

## Start from an MCP client

Use the absolute path reported by `command -v markweave`. Replace the paths in these examples.

- **Claude Desktop**. Add this entry under `mcpServers` in the Developer settings configuration.
  [Claude Desktop setup](https://modelcontextprotocol.io/docs/develop/connect-local-servers)

  ```json
  {
    "mcpServers": {
      "markweave": {
        "command": "/absolute/path/to/markweave",
        "args": ["--token-file", "/private/markweave.token", "mcp", "--profile", "automation", "--allow-dir", "/workspace/documents"]
      }
    }
  }
  ```

- **Claude Code**. Register the command as a stdio server.
  [Claude Code MCP setup](https://code.claude.com/docs/en/mcp)

  ```bash
  claude mcp add --transport stdio markweave -- /absolute/path/to/markweave \
    --token-file /private/markweave.token mcp --profile automation --allow-dir /workspace/documents
  ```

- **VS Code**. Put the same `command` and `args` under `servers.markweave` in `.vscode/mcp.json`
  or your user MCP configuration. Set `"type": "stdio"`.
  [VS Code MCP configuration](https://code.visualstudio.com/docs/copilot/customization/mcp-servers)

## Convert and download

Call `convert_markdown` with `markdown` or `input_path` for a Markdown file or a ZIP with local
assets. Set `allow_large_archive: true` only after confirming an upload above the service's
standard size limits. Use `get_conversion_options` to see the service's limits.

The tool returns the job and its warnings. It waits up to 120 seconds by default. Use
`timeout_seconds` up to 300 seconds or set `wait: false` for immediate submission.
If the wait expires, use the returned job ID with `get_job_status`.
If status polling fails after submission, the error includes the existing job ID.

Call `download_job_result` with `job_id` and `output_path` to receive the saved path, size
in bytes, and SHA-256. Use the result's extension (`.docx`, `.html`, `.odt`, `.pdf`, `.pptx`, or `.zip`).
Set `overwrite: true` to replace an existing file. Downloads are limited to 256 MiB by
default. Set `--max-download-bytes BYTES` to change this limit.

## Local file access

Grant a project or documents directory with `--allow-dir`. Repeat it to grant multiple
directories. With no flags, the working directory is the grant. If it is your home directory
or an ancestor of your home directory, including `/`, pass an explicit directory to start
the server. Markweave checks both `HOME` and the account home from the system user database,
including symlink targets, and treats an empty `HOME` as unset. If neither home is known,
either one is relative, or the check cannot complete, the server also asks for `--allow-dir`.
Relative paths start at the working directory, so the server must start from an existing
directory even when you pass `--allow-dir`.

The home check only refuses your own home and its ancestors. When it succeeds, starting the
server from a directory under `/home`, such as another account's home or a shared directory,
can expose files there that belong to other users, as long as your account can read them and
they meet the path restrictions below. The server also follows mount points: bind mounts and
other file systems mounted below a granted directory are reachable through it. Grant the
narrowest project directory instead.

Inputs must be regular `.md`, `.markdown`, `.mkd`, or `.zip` files. Paths below a granted
directory cannot contain hidden components, symlinks, or parent traversal. The CLI profile
directory, configured token file, and process files are protected separately.
