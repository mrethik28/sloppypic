# sloppypic

Turns a casual request into three posters that don't look AI-made, built as editable HTML and SVG.

```bash
uv sync
uv run playwright install chromium
uv run sloppypic "I want a poster for a jazz night on the 19th of January 2027 at Hobart Rd"
```

Needs the [Claude Code](https://claude.com/claude-code) CLI, logged in. Results go to `runs/`: open `index.html` to compare the three. Each comes as HTML, PDF and PNG. Running again with the same `--out` folder continues where it stopped.

## How it works

1. **Research** finds wordplay, visual links and the clichés to ban, then picks three personas.
2. **Taste:** each persona thinks of eight ideas and writes a brief for the best one.
3. **Builder** draws the poster, looks at it and cleans it up.
4. **Review:** code checks text, contrast, edges and export. A stranger says what they see, then the persona asks for fixes. If a fix makes the poster worse, the earlier version is kept.

The prompts are in `prompts/`. `examples/jazz/` is the first hand-run test.
## Web application

```bash
SLOPPYPIC_ENV=development uv run uvicorn sloppypic.web:create_app --factory --reload
```

Open http://127.0.0.1:8000 and create an account. The app includes multimodal intake, background poster jobs, a result gallery and a direct-manipulation editor. Projects and account data are stored in `sloppypic.db`. The application secret is stored beside it in `secret.key`; back up both files together.

For a deployed server, omit `SLOPPYPIC_ENV=development`, use HTTPS, and set `SLOPPYPIC_SECRET_KEY` to a long random value. Secure cookies are enabled outside development and test environments.

Each user can choose Claude, Codex or OpenCode in **Settings**. Claude subscription jobs use the logged-in `claude` CLI. Codex and OpenCode subscription jobs use providers logged in through OMP. A user can instead save an API key; it is encrypted in SQLite and passed only to that user's job subprocess. Set `SLOPPYPIC_MODEL` in a custom launch environment to override the default OMP model.

External asset search and an asset library are not part of this version.
## Google sign-in

Create a Web OAuth client in Google Cloud Console and register this callback:

```text
https://YOUR_DOMAIN/auth/google/callback
```

Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in the server environment. Google sign-in uses Authorization Code with PKCE, signed one-time state, nonce and verified ID tokens. A verified Google email can link to an existing email/password account.

For a hosted bring-your-own-key deployment, set `SLOPPYPIC_BYOK_ONLY=1`. This removes subscription access and prevents jobs from using subscriptions installed on the server.
