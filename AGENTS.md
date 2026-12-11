# AGENTS.md

SIP telephony toolkit: place calls via PJSIP, play WAV/TTS audio, record and transcribe responses (CLI `sipstuff`).
Code, docs and commit messages are in English.

## Commit messages

Format:

```
<summary>

- <change 1>
- <change 2>
```

Rules:

- Subject: just the summary, no type or scope prefix (no `feat:`, `fix:`, `docs:`, no `feat(<area>):`), no trailing
  period, at most 72 characters.
- Summary in English, imperative mood, capitalized: `Add`, `Update`, `Remove`, `Fix`, `Bump`.
- One blank line, then a bullet list (`- `), one bullet per logical change, each starting with a capitalized imperative
  verb and ending with a period.
- Put file names, modules, classes, functions, config keys and env vars in backticks: `sipstuff/cli.py`,
  `--openvino-device`, `SIP_SERVER`.
- A version bump is its own bullet: `- Bump version to X.Y.Z.`
- Describe what the diff changes. Do not invent motivation, test results or deployment state.
- No emojis, no em dashes, no `Co-Authored-By` or other trailers, no closing remarks.
- Never copy secret values (tokens, passwords, private keys) or personal data (names, addresses, IPs, hostnames) from
  the diff into the message; name the variable or file instead.
- Output only the commit message, without a code fence.

Example:

```
Pin PJSIP 2.18 in Dockerfile and install script

- Set the PJSIP version to 2.18 in `Dockerfile` and `dist_scripts/install_pjsip.sh`.
- Update `README.md` for the new version.
```

## Code

- Code comments: one line, only for constraints (what breaks, which version, which upstream bug), no em dashes.
- ruff format with line length 120, isort, mypy clean (`make prepare` runs tests and pre-commit).
- Markdown tables are column-aligned.
- Never put real credentials in this repo; secrets live in untracked `*.local.*` files (`repo_scripts/include.local.sh`,
  `.hf-token.local`), which are never committed or printed.
