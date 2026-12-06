# Plan vocabulary

One set of words, colours, marks and line styles for plans, used the same way
by the planner's tool answers, plan exports, the viewer and these docs. If a
screen or an answer needs a word that is not here, add it here first.

## Three colours

| Colour | Means | Used for |
| --- | --- | --- |
| Red `#c62828` | needs a person's attention | open, missing, unplanned, contradicted, stale |
| Indigo `#3949ab` | the plan changes it | planned, must change, change, add, remove, modify, link, unlink |
| Grey | settled, nothing to do | covered, not affected, done |

No other colour carries plan meaning.

## Why a place is in the plan

| Word | Means |
| --- | --- |
| planned | a step names it |
| must change | it changes because a step changes something it is part of or depends on |
| re-test | it uses what a step changes; it may keep working unchanged |
| named by the intent | it uses a library the intent names that no step covers yet; a file or component decided not affected as a whole does not settle it, a step for the library or a decision on the library does |

## What was decided about a place

| Word | Mark | Colour | Means |
| --- | --- | --- | --- |
| open | ● | red | the plan reaches it and nothing is decided yet |
| change | ✎ | indigo | it needs its own work |
| covered | ✓ | grey | a step already handles it |
| not affected | – | grey | the plan reaches it but nothing changes there |

## Proposed code

| Word | Mark | Drawn as |
| --- | --- | --- |
| add | + | dashed indigo box |
| remove | − | indigo box, name struck through |
| modify | ~ | indigo box, naming what changes (name, place, signature, behaviour) |
| link | → | one dashed indigo line, labelled `link: <kind>` |
| unlink | ↛ | the same dashed indigo line, labelled `unlink: <kind>` |

A planned link is always the same line style. Replace, rename and move are
written with these five words (remove + add, modify · name, modify · place).

## After the code exists

| Word | Mark | Colour | Means |
| --- | --- | --- | --- |
| done | ✓ | grey | the change in the code matches the plan |
| missing | ! | red | the plan says change it and the code does not |
| unplanned | ? | red | the code changed and the plan does not mention it |

## Warnings

| Word | Colour | Means |
| --- | --- | --- |
| contradicted | red | a decision disagrees with what the graph now shows |
| stale | red | the plan was made on an older snapshot of the code |
| moved | red | the place a decision was about is no longer where it was |
