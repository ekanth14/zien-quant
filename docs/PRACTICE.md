# The practice page

The [Practice page](http://127.0.0.1:8900/practice) replays a past market day with pretend money. You see only what was known at each
moment: the bars that had closed, and the radar's alerts up to then. Buy, sell or sell short, then let the clock run on.

- **The money:** ₹2.5 lakh for each session, with Indian taxes and charges, and 0.03% lost on every fill.
- **The days:** any day of your price archive with enough shares. Most days have 15-minute bars only, so a stop can't be placed more finely
  than that. When a bar touches both the stop and the target, the stop counts.
- **Nothing is kept:** the trades stay in your browser and never reach the paper account.

The idea comes from pull request 6 by chethanchintu. That version showed four companies a day, picked with knowledge of how the day ended.
This one shows every alert, so a day isn't easier than it was.

**A good result here proves little.** You may remember the day, and a handful of trades is mostly luck.

## Measuring on a chart

On the Desk and Practice charts, press **MEASURE** and drag from one point to another to see the change between them. Dragging with the
right mouse button does the same without the button.
