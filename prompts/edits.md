Reply with edits, not with the file. Each edit replaces one piece of the current file:
- **find** is copied from the file exactly, character for character, and long enough to occur only once.
- **replace** is what stands there instead. Leave it empty to remove the piece.
- **every** is true only if the same piece must be replaced everywhere, such as one color.

Edits are applied in order. Change only what the task needs, with as few and as short edits as you can. To redraw an object, replace its whole element or group. If nothing needs to change, return no edits.
{problem}