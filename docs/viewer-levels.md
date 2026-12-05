# Viewer levels: the drawn architecture and the side panel

The service map draws every component and every stored link at once. That is
complete, but it is not how people draw a system, and it does not fit a
narrow panel beside the code. This page describes the drawn views: what they
show, the rules that build them, and why every rule is general.

## What people draw

Studies of how engineers sketch and read system diagrams agree on a few
points:

- informal boxes and arrows, not a formal notation (Baltes and Diehl 2014,
  Petre 2013);
- few boxes per picture: diagram size hurts understanding more than any other
  measured factor (Störrle 2014, 2016);
- a layout that carries meaning, with few line crossings (Purchase 1997);
- groups taken from the structure people declared, checked against the code,
  rather than found by clustering alone (Murphy and Notkin's reflexion
  models; Lutellier et al. 2018 on clustering accuracy);
- start from the code in front of you and widen step by step (Sillito et al.
  2008), with the context beside the editor (Karrer et al. 2011, Stacksplorer)
  and the rest expanded on demand (van Ham and Perer 2009).

## Levels

The side panel shows one picture at a time, at one of five levels, with a
switch to move between them:

| Level   | Shows                                                          | Read from |
|---------|----------------------------------------------------------------|-----------|
| System  | the areas of the system and the lines between them             | `/api/view/architecture` |
| Area    | the runnable parts of one area, and the parts outside it they talk to | `/api/view/architecture?area=` |
| Service | the folders of one component                                   | `/api/view/inside` |
| Folder  | the files of one folder                                        | `/api/view/inside?path=` |
| Code    | the declaration at the cursor: callers, calls, shared data, impact | `/api/lens` |

Going up keeps the box that holds the cursor highlighted. Clicking a box
goes down into it. A back button returns to the last picture, and the panel
either follows the cursor or holds still.

A picture of up to nine boxes is drawn whole. A larger one keeps the box in
focus and the boxes one line away from it, up to nine, and lists the rest
under it ("+N more not drawn"), each of which can be added back. Around a
focus only the focus's own lines are drawn, as one column: every box in its
layer band, one box per row, the focus first and its hops joined to it by
one trunk. Nothing crosses, the text keeps its size in a narrow panel, and
the words of each line sit on the box at its other end.

## What a line of code opens

`/api/open?path=&line=` picks the first picture for a line, by one rule:

- on a declaration's own line, the code level for that declaration;
- on any other line, the lowest level where that line's own stored links
  cross a boundary: a link to a table, column, datastore or message
  destination opens who else uses it; a request to a route or method opens
  the area with the box serving it brought forward; a call into another
  drawn component opens the area with that component brought forward; calls
  within the component, or into a library built into it, stay at the code
  level. Around a focus the area picture is the focus and its hops, so this
  is the "service and its neighbours" picture;
- a declaration with no stored calls or contracts says so in one line and
  still shows its impact;
- a line with no stored links keeps the picture already shown;
- a file outside every component (a deploy or config file) opens the system.

## The drawn architecture

`architecture_view.py` builds the system and area levels from the service
map and the contract roles of the code inside each component:

1. **Runnable boxes.** A deploy unit that deploys one package is drawn as
   that package; one that ships several (a server image that also carries
   the web files it serves and bundled tools) is drawn as the one of them
   that serves requests, when exactly one does. One unit is often declared
   in several manifests (a base and its overlays, a Compose file per
   environment, a chart and a rendered release, one copy per namespace);
   declarations with the same kind and name (namespace dropped) are drawn as
   one box, unless they deploy different packages. When one declaration runs
   a whole workspace (a dev setup mounting the repository) and another a
   package inside it, the package inside is drawn. A unit that builds from a folder of the repository but was not
   traced to a package is drawn with the services and says so; when its
   build context is the whole repository, its Dockerfile's folder places
   and names it. A unit that runs an image from elsewhere (a database, a
   queue, a proxy) is drawn only
   when something talks to it; the rest are listed as not linked. A package
   with no runtime link and no contract role only builds into others: it is
   listed, not drawn.
2. **Layers** from contract roles: clients request routes or methods and
   serve none; entry points serve requests that no other server makes;
   services serve requests of other servers; background work consumes
   messages and serves no requests; data and infrastructure are deploy units
   running outside images. A box with runtime links but no role is drawn with
   the services and says so. At the system level an area sits in the layer
   of its busiest box, the one with the most lines.
3. **Areas** from folders: the boxes' folders, split while an area holds more
   than twelve boxes and a deeper folder still tells them apart. Units
   running outside images form their own area. A system of at most fifteen
   boxes is one picture. When the folders give more than eight areas (many
   sibling folders of one or two boxes), folders with no line to the rest
   form one area, and the most strongly linked folders are merged, greatest
   gain in modularity first, until eight remain. Merged areas are marked
   suggested, since they come from the links rather than declared structure,
   and named by their busiest box ("server and 6 more"); an area of one box
   is named by that box.
4. **Lines**: one per pair of boxes and direction, with what flows along it
   in words (`calls · 3 HTTP routes`, `sends · order.created`). Requests
   point from the caller to the server; messages and shared data point the
   way the data goes. A configured connection between boxes that already
   call or share through a contract is not repeated in the words. Boxes show
   the last part of path-like names (a module path, `Deployment/ns/name`).

The layout holds each box to its layer (ELK's partitioning), so the picture
always reads from the clients at the top to the data at the bottom.

## Why the rules are general

Every rule reads only kinds the analysis tools write for every language:
components and the folders they live in, deploy links, contract kinds, and
the relationship types from code to contracts. No rule reads a name for its
meaning: deploy declarations are matched only on the kind and name the
orchestrator itself identifies them by. Ties are
broken by sorting ids, so the same graph always gives the same picture.
