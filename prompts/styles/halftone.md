---
suits: music, politics, events, anything loose and physical
avoid: small detailed scenes
---
**Halftone print.** The poster looks printed in two or three spot inks. Tones are made of dots that grow and shrink, and inks overlap to make an extra color, slightly out of register.

In SVG: rows of circles whose radius changes across the form, or a few <pattern> fills with different dot sizes stepped from light to dark. Draw the overlap as its own shape in the mixed color, because blend modes are not allowed. Shift one ink by a few pixels everywhere, in the same direction.

Use big dots that are clearly visible from a distance, and leave some solid areas for them to play against.

It fails when dots are only a texture laid over a flat drawing.
