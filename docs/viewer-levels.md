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

The side panel shows one picture at a time, at one of five levels. The
panel is a stack of bands, one per level the place in view has (System,
Area, Service, Folder or File, Code), described below under "Strata":

| Level   | Shows                                                          | Read from |
|---------|----------------------------------------------------------------|-----------|
| System  | the areas of the system and the lines between them             | `/api/view/architecture` |
| Area    | the runnable parts of one area, and the parts outside it they talk to | `/api/view/architecture?area=` |
| Service | the folders of one component, and the parts at the other end of what it requests, serves, publishes and consumes | `/api/view/inside` |
| Folder  | the files of one folder                                        | `/api/view/inside?path=` |
| Code    | the declaration at the cursor: callers, calls, shared data, impact | `/api/lens` |

### Strata

The panel lays its levels out as stacked bands. Each band is one row: the
level's word and the names at that level, with the one on the path to the
place in view outlined (the areas of the system; the running parts of the
area; the folders and files at the top of the part; the declarations of
the file). The band of the level shown opens under its row with the
picture. Tapping a band's word goes to that level; tapping a name goes
into that place. The name on the path keeps everything below it, so going
up and down again comes back to the same code; any other name starts
afresh below its level. In a narrow pane a tap on a box in the picture goes
into it. The panel carries no titles, captions or hints: the bands say
where you are and the picture says what is there.

The panel follows the editor's cursor: a line opens at the lowest level
where its links leave their box (`/api/open`). The pin on the first band
holds the panel still while the cursor moves. Colours come from the host's
theme (the editor's in VS Code). On a wide screen the picture keeps a side
column with what the box in the middle serves, calls and uses, and a move
into it; a part with no code of its own (an image, a store declared only in
deploy files) opens into the busiest part linked to it that has.

While the next picture loads, the box being opened is drawn in the middle
at once with grey places for its neighbours, and the picture Open would
show next is asked for ahead, so most moves show at once. Answers are kept
per snapshot (a snapshot never changes), so going back is instant too.

Every level draws the same kind of picture: the box in focus in the middle,
what leads into it in one row above, what it leads to in a row below and
one more step down from those, at most three boxes to a row. Names are
shown in full: a long name wraps between words, then after a slash, dash,
dot or before a capital inside a word, and a row grows as tall as its
tallest box. What a picture leaves out is still a tap away as a name in
its level's band. A small pencil at the corner of a picture arranges it
(rename, hide or pin boxes). A line runs straight down
wherever its two boxes share some width, and bends only where they share
none; with more than one box above or below, the focus spans the picture so
every line drops straight into it. Boxes outside the part in
view are dashed and marked ↗; at the area level the area's own boxes sit in
a dashed rectangle named after the area. The frame is drawn only when it
adds no crossing: no outside box inside it, and no line crossing its edge
except once on its way out. Otherwise the title alone names the area.

At the service level a request, route or message the component shares with
another part is drawn as a line to (or from) that part, named by the
contract (`PlaceOrder · gRPC`, `POST /orders`); a contract nothing else in
the repository uses keeps a box of its own, and links that only carry a
contract's generated types are left out. Boxes that hold only test files
(by the same path rules the impact walk uses) are not drawn, and neither
are the tests that call a declaration.

**Flows** (`/api/view/flows`): under the service picture, what the part
does, one flow per entry. An entry handles a route or method, consumes a
message, or is code nothing in the graph calls (drawn dashed: no known
trigger). Each flow opens into its steps in the order the code runs them:
the tables and columns it reads and writes, the calls whose answer or
failure it checks (and whether it stops there), what it requests and
sends, the settings it reads, and what its route takes and answers. Every
step is a link the graph already holds, so the rule is the same for every
language. A tap on a step opens its code; a request or message step
leads on (`→ catalog`) to the code that answers it in the other part. The count of calls the graph
could not follow is said under the steps, so a blind spot is named, not
hidden. With a plan drawn, a flow and its steps take the plan's colour:
red needs you, indigo the plan changes it, grey settled; code the plan
adds is a dashed indigo step where it goes. A plan with a layer also
marks what it does to each flow's behaviour (proven, added, removed,
look here, blind; see `docs/plan-vocabulary.md`) and lists the
signature lines it removes (−) and adds (+) above the steps.

**Follow this request** (`/api/lens/path`): from a declaration, the
requests it sends, the messages it publishes and the stores it writes,
itself or through code it calls in its own component, in call order. A
request is followed into the code that handles it and on from there, depth
first, up to four hops and twelve legs, each leg numbered with its real
route, method or topic name. A leg the walk did not follow on (a store
written, a handler that sends nothing further) is listed beside its sender
with where it goes. It is drawn as a sequence diagram: one column per part
in the order the request first reaches it, the code at the cursor first,
each leg a numbered arrow to the part that answers it with a bar while it
works and a dashed line back. Tapping a leg opens the code that handles
it.

A small mark before each name says what kind of thing the box is, read from
what it is and never from its name: ● a running part, with the language of
its build manifest (Go, JS, Py); ⛁ a store (a data-layer part with no code
here, or a table or column contract); ≡ a queue or topic; ⇄ a route or
method; ▯ a file; ƒ a function or method. Stores and topics are drawn as
drums, and a dashed box marked ↗ sits outside the part in view.

At the code level, **If this stops working** lists each entry point the
impact walk reaches as a row (⇄ a route or RPC handler with what it serves,
▶ a program start, ○ code nothing calls directly) with where it is; tapping
one opens that code. Data the declaration shares with code it never imports
is listed the same way; tapping one shows who else uses it.

Fields the declaration holds whose value travels (copied into another
field, mapped to a column, or the same field of a message on both sides of
a wire) are listed under **Fields whose value travels**, busiest first.
Tapping one opens the field level below code: the field in the middle and
the places its value reaches within four steps, each line worded by how
the value moves (`is copied to`, `is read by`, `maps to column`). It reads
`/api/view/field` and is drawn like every other focused picture.

People can rename, hide and pin a box as the picture's centre, and keep a
box in the picture: a kept box comes first in its row, in the order the
person set with the arrows, and never moves to "more" (only a box with a
line to the middle can be kept). The change is kept per picture in the
browser and the picture looks the same the next time it opens. "Save
layouts to a file" writes every saved picture to `deepthought-layouts.json`
(format `deepthought-layouts/1`, pictures keyed by repository, level and
scope), which can be kept beside the code or passed to a colleague; "Load
layouts" reads one back, replacing the pictures it holds.

On a wide screen the same picture is drawn larger, spread over the width
it has at the same text size. Beside it sit where it is in the system (the
areas, the one in view filled; tapping one opens it), what its middle box
serves, calls, reads and writes (from the lines of the picture), and Open.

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

`maps/architecture.py` builds the system and area levels from the service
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
3. **Areas** from what the repository declares, else its folders. The
   parts are grouped by the first of these that groups them: the owners
   CODEOWNERS names (a package is in an owner set's area when that set owns
   more than half of its files; a workspace root by its manifest's owners),
   the Kubernetes namespaces other than `default` its deploy units
   declare, the Compose profiles its services are declared in. A deploy
   unit's groups go with the package it is drawn as. A grouping groups the
   parts when it puts at least half of them in exactly one group, in at
   least two groups, and some group holds more than one part; the parts
   left over form one area ("No single owner", "In several namespaces").
   When nothing declared groups the parts, the boxes' folders do: split
   while an area holds more than twelve boxes and a deeper folder still
   tells them apart. Units running outside images form their own area. A
   system of at most fifteen boxes is one picture unless a grouping is
   picked. When a grouping gives more than eight areas (many sibling
   folders of one or two boxes), areas with no line to the rest form one
   area, and the most strongly linked are merged, greatest gain in
   modularity first, until eight remain. Merged areas are marked
   suggested, since they come from the links rather than declared
   structure. A merged area is named after its busiest part (most lines,
   then most files), never after a folder, and its box lists its parts
   busiest first (`api, worker, mailer +3`); an area of one box is named by
   that box, unless a declaration names it.

   On a wide screen a picker above the system picture offers the other
   groupings (its tooltip says where the areas come from and how many of
   the runtime lines between parts stay inside one area, such as `Areas by
   owners declared in CODEOWNERS; 64% of lines stay inside an area.`): it
   offers the groupings that group the
   parts: owners, namespaces, Compose profiles, folders, and the runtime
   links alone (areas found by modularity over the lines, every one marked
   suggested). Comparing the share of lines inside shows where the declared
   structure and the running code part ways. The pick is kept per
   repository in the browser (`/api/view/architecture?group_by=`,
   `/api/open?group_by=`).
4. **Lines**: one per pair of boxes and direction, with what flows along it
   in words (`calls · 3 HTTP routes`, `sends · order.created`; one method
   called reads as the method and how it is called, `PlaceOrder · gRPC`,
   and one route as the route, `POST /orders`). Requests
   point from the caller to the server; messages and shared data point the
   way the data goes. A configured connection between boxes that already
   call or share through a contract is not repeated in the words. Any
   other configured connection says only what its own address says: its
   URL scheme and port (`HTTP :8080`), or its port (`port 4317`). When the
   address names neither, the line reads as the setting that holds the
   address (`IMAGE_PROVIDER_HOST`), which is where a reader looks to see
   how the two connect; user names, passwords, hosts and paths are never
   shown. Boxes show
   the last part of path-like names (a module path, `Deployment/ns/name`).

The layout holds each box to its layer (ELK's partitioning), so the picture
always reads from the clients at the top to the data at the bottom.

## Plans drawn on the levels

Plans the planner keeps in the graph (`plan_loop`: refined in rounds, every
change a commit on a `draft` branch, `main` once a person accepts it) are
listed beside plan files when the panel opens (`/api/plans?repo=`), named
`graph:PLAN_ID`. Nothing is written: the viewer reads the plan's commits and
replays its steps in memory once per head commit.

A picked plan is drawn in place, on the pictures themselves (words,
colours and marks: [plan-vocabulary.md](plan-vocabulary.md)). Picking one
opens the system picture, centred on what the plan changes most:

- the plan's headline as a note above the picture, with how many decisions
  are still to make (`12 to decide`);
- the plan read like a diff: each box it changes gets a gutter stripe (green
  added, blue changed, red removed, name struck through) and a note joined to
  it by a thin line, with how many pieces of code it adds, deletes and changes
  (`8 new · 40 deleted · 600 changed`) and the code it
  is most about; tapping a note opens that code;
- parts the plan adds as dashed boxes, planned links as one dashed line
  (`link: requests`, `unlink: requests`); boxes it does not change fade on a
  wide screen and are left out on a phone.

Opening a box repeats the same picture one level down, to the code level,
where the declaration's note gives its decision and the links the plan adds
or takes away are drawn to their boxes (new code dashed).

### Proposed code

A plan also says what the code should become, with five moves: add a node,
remove one, modify one (its name, location, signature or behaviour), and
link or unlink two (`plan_overlay`; replace, rename and the like are
shorthands). The export carries these as `overlay`, and the viewer draws
each move the same way at every level, for any language, all in the one
colour that means "the plan changes it":

- **+ add** in a dashed box, **− remove** struck through, **~ modify**
  naming what changes;
- a planned link is one dashed line labelled `link: calls`, and the same
  line labelled `unlink: calls` when the plan takes it away; on the system,
  area and service levels it joins the boxes its ends fall in, and boxes at
  either end never fade;
- on the code level, the change on the declaration in the middle and on
  the code drawn around it, with a box of its own for the other end of a
  link when that end is not drawn yet.

The server places every change by the file it is about; new code by the
file or folder it goes in (the first file under a folder), or by the file
declaring the name it is put beside. A change it cannot place is listed on
the plan page and not drawn.

## Why the rules are general

Every rule reads only kinds the analysis tools write for every language:
components and the folders they live in, deploy links, contract kinds, the
relationship types from code to contracts, and the groups declared in files
every language shares (CODEOWNERS, Kubernetes namespaces, Compose
profiles). No rule reads a name for its
meaning: deploy declarations are matched only on the kind and name the
orchestrator itself identifies them by. Ties are
broken by sorting ids, so the same graph always gives the same picture.
