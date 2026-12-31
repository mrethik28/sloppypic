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

Open http://127.0.0.1:8000 and create an account. Describe the poster in the chat bar, and choose an audience and an art style if you want. Add, paste or drop up to 12 photos, logos or sketches (PNG, JPEG, WebP or SVG, 20 MB each). Under each picture you choose what it is for: **In the poster**, **Only inspiration**, or **Host decides**. The Host first asks up to three questions if something important is missing, such as the audience or the start time. You can skip them. While the posters are made, each designer writes a small book about their poster and you see the drawing appear. Select a poster to open its book, look through its drafts and chat with its designer about the draft in view. A question gets an answer. A wish becomes a new draft, made from the one you are looking at, and older drafts stay. You can add more pictures to a message, and change what a picture is for beside the posters. Without a poster in the chat bar you can talk in general; the app then asks whose poster to change. You can stop a designer at any time; without a word from you, they carry on after 3 minutes. Finished posters open in an editor. Move, resize, group and reorder the parts, type on the poster, and change its colors. Parts snap to each other, to the centre and to the margins; hold ⌘ or Ctrl to place them freely. You can also select a part and ask its designer to change only that part. A downloaded HTML poster has its pictures inside the file. Projects and account data are stored in `sloppypic.db`. The application secret is stored beside it in `secret.key`, and each user's pictures in `library/`; back them up together with `runs/`. Nobody else can see a user's pictures.

For a deployed server, omit `SLOPPYPIC_ENV=development`, use HTTPS, and set `SLOPPYPIC_SECRET_KEY` to a long random value. Secure cookies are enabled outside development and test environments.

Each user can choose Claude, Codex or OpenCode under **Model access** in the account menu. Claude subscription jobs use the logged-in `claude` CLI. Codex and OpenCode subscription jobs use providers logged in through OMP. A user can instead save an API key; it is encrypted in SQLite and passed only to that user's job subprocess. Set `SLOPPYPIC_MODEL` in a custom launch environment to override the default OMP model.

Only your own pictures are used. There is no search for stock pictures.
### The editor's code

The editor is written in TypeScript in `editor/`. The built file, `sloppypic/static/editor.js`, is part of the repository, so you need Node.js only to change the editor:

```bash
cd editor
npm install
npm run build
```

## Google sign-in

Create a Web OAuth client in Google Cloud Console and register this callback:

```text
https://YOUR_DOMAIN/auth/google/callback
```

Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in the server environment. Google sign-in uses Authorization Code with PKCE, signed one-time state, nonce and verified ID tokens. To add Google to an existing password account, sign in with the password and select **Connect Google** in your profile. Google sign-in does not link accounts automatically, because registration does not verify email addresses.

For a hosted bring-your-own-key deployment, set `SLOPPYPIC_BYOK_ONLY=1`. This removes subscription access and prevents jobs from using subscriptions installed on the server.

API-key jobs call the Anthropic or OpenAI API directly and need no CLI. OpenCode Go permits coding agents only, so OpenCode is available through a local OMP login but not with an API key.

## Deployment

The server needs Docker, a domain that points to it, and open ports 80 and 443. The image runs on Arm64 and x86-64.

```bash
cp .env.example .env    # then fill in the values
docker compose up -d --build
```

Caddy gets the HTTPS certificate. Accounts, posters and uploads are in the `data` volume. Back up that volume and `SLOPPYPIC_SECRET_KEY` together: saved API keys cannot be read without the key.

Run one application process only. The job limits are held in memory.
