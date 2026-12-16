# Plan vocabulary

One set of words, colours, marks and line styles for plans, used the same way
by the planner's tool answers, plan exports, the viewer and these docs. If a
screen or an answer needs a word that is not here, add it here first.

## Three colours

| Colour | Means | Used for |
| --- | --- | --- |
| Red `#c62828` | needs a person's attention | open, missing, unplanned, contradicted, stale |
| Indigo `#3949ab` | the plan changes it | planned, must change, change, add, remove, modify, link, unlink |
| Grey | settled, nothing to do | covered, done |

No other colour carries plan meaning.

## Why a place is in the plan

| Word | Means |
| --- | --- |
| planned | a step names it |
| must change | it changes because a step changes something it is part of or depends on |
| re-test | it uses what a step changes; it may keep working unchanged |

## What was decided about a place

| Word | Mark | Colour | Means |
| --- | --- | --- | --- |
| open | ● | red | the plan reaches it and nothing is decided yet |
| change | ✎ | indigo | it needs its own work |
| covered | ✓ | grey | a step already handles it |

## Proposed code

| Word | Mark | Drawn as |
| --- | --- | --- |
| add | + | dashed box with a green gutter stripe |
| remove | − | box with a red gutter stripe, name struck through |
| modify | ~ | box with a blue gutter stripe |
| link | → | one dashed indigo line, labelled `link: <kind>` |
| unlink | ↛ | the same dashed indigo line, labelled `unlink: <kind>` |

A planned link is always the same line style. Replace, rename and move are
written with these five words (remove + add, modify · name, modify · place).

## A plan on a picture reads like a diff

The viewer draws only what the plan does to code, in the colours an editor's
gutter uses: green added, blue changed, red removed. A decision to `change` a
place counts as changed. A box gets one stripe: red only when everything the
plan does there is a removal, green only when everything is an addition, blue
otherwise. Its note counts pieces of code (functions, classes, fields, files; not
lines), in words and the same colours (`8 new · 40 deleted · 600 to change
(150 written)`), each counted once. A change the plan already has proposed code
for is `written`; one only decided is `to change`; when every change is written
the words are just `changed`. and names the code it is most about; tapping the note opens that code. Boxes the plan does not change are
faded (wide screens) or left out (phones).

Decisions still to make (`open`) are not drawn on boxes: the plan's note says
how many are left (`12 to decide`). Covered places are not
drawn either. These colours belong to pictures only; tool answers keep the
words below.

## What a plan does to a flow

A flow is one entry and the steps it runs. When a plan has a layer, each flow
it reaches gets one mark (`query/shape/compare.py`):

| Word | Colour | Means |
| --- | --- | --- |
| proven | indigo | what it reads, checks, writes, sends or answers changes; the lines added and removed are listed |
| added | indigo | the flow exists only with the plan |
| removed | indigo | the flow exists only without the plan |
| look here | red | same steps, but it runs changed code, reads data a changed flow writes, or handles a route or message whose sender the plan changes |
| blind | red | same steps, runs changed code, and holds calls the graph could not link |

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
