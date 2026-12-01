# Dashboard and presentation design

The dashboard (`output/dashboard.html`) and the deck (`output/presentation.html`) are generated from
`src/minproj/templates/` by `minproj.story`. Both are dark, with one yellow accent for power delivered and red
for villages still without electricity.

Colours by programme: grid extension yellow `#f2b632`, solar mini-grid violet `#9085e9`, solar home systems
green `#199e70`, reliability upgrade as a grey ring `#a8a79e` so it never relies on colour alone, and verify
first in dark grey `#6b6a64`.

```text
+------------------------------------------------------------------------+
| Rural electrification plan              Map  Strategies  Start  Method |
+------------------------------------------------------------------------+
| Headline: dark and weak-supply villages      | Detection bars          |
| Lede with phases and total capital           | (still dark, weak, ...) |
+------------------------------------------------------------------------+
| [panel]                       MapLibre map on a dark basemap           |
|  programme toggles + counts   villages red until their phase is built  |
|  Play · Now · 1 · 2 · 3 · 4   feeder spans drawn from substations      |
|  villages / households        [explainer card: detect, score, rank,    |
|  capital committed + bars      connect, cost, then the village lights] |
+------------------------------------------------------------------------+
| Programme cards with rules, households, cost and phase bars            |
| Phase-1 districts table                                                |
| Method in four steps, link to the deck                                 |
+------------------------------------------------------------------------+
```

The map opens on "Now" with every planned village red. Play steps through the phases; future phase buttons are
greyed out. With "Explain one village per phase" on, the camera flies to the top village of one programme,
reveals its calculation step by step, traces its feeder from the substation, and turns it from red to its
programme colour.
