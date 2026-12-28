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
