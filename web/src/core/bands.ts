import type { ArchitectureView, Box, DrawnBox, InsideView } from './view';
import type { Spot } from './Panel';

/**
 * The names each band of the panel lists (docs/viewer-levels.md, "Strata"):
 * the places at that level beside the one on the path, each with where it
 * goes. Pure, so the picture they make can be tested without a graph.
 */
export interface BandItem {
  key: string;
  name: string;
  on: boolean;
  /** What changes in the place in view when this name is picked. */
  to: Partial<Spot> | null;
}

const under = (path: string | undefined, root: string) => !!path && (path === root || path.startsWith(root.endsWith('/') ? root : `${root}/`));

/** The areas of the system, when it has more than one. */
export function areaItems(view: ArchitectureView, spot: Spot, name: (b: Box) => string = (b) => b.name): BandItem[] {
  if (view.level !== 'system') return [];
  return view.boxes.map((b) => ({ key: b.id, name: name(b), on: b.id === spot.area, to: { level: 'area', area: b.id } }));
}

/** The running parts of an area (or of the whole system when it is one area) that have code to open. */
export function serviceItems(view: ArchitectureView, spot: Spot, name: (b: Box) => string = (b) => b.name): BandItem[] {
  if (view.level === 'system') return [];
  return (view.boxes as DrawnBox[])
    .filter((b) => !b.outside && b.open?.component)
    .map((b) => ({
      key: b.id,
      name: name(b),
      on: b.id === spot.drawn || b.open!.component === spot.component,
      to: { level: 'service', component: b.open!.component, drawn: b.id, area: b.area ?? spot.area },
    }));
}

/** The folders and files at the top of a part, the one holding the place in view marked. */
export function folderItems(view: InsideView, spot: Spot): BandItem[] {
  const here = spot.folder || spot.file;
  return view.boxes
    .filter((b) => b.group === 'inside' && !b.test && b.open?.path && !b.open.symbol)
    .map((b) => ({
      key: b.id,
      name: b.kind === 'folder' ? `${b.name.replace(/\/$/, '')}/` : b.name,
      on: under(here, b.open!.path!) || under(spot.file, b.open!.path!),
      to: { level: 'folder', folder: b.open!.path! },
    }));
}

/** The declarations of one file, the one holding the line in view marked. */
export function codeItems(view: InsideView, spot: Spot): BandItem[] {
  // The file itself and the parameters of its functions are not places to go to.
  const decls = view.boxes.filter((b) => b.group === 'inside' && !b.test && b.file_path && b.line && b.kind !== 'File' && b.kind !== 'Parameter');
  const line = spot.lens?.path === decls[0]?.file_path ? spot.lens?.line ?? 0 : 0;
  // The declaration the line sits in: the last one starting at or before it.
  const at = decls.filter((b) => b.line! <= line).sort((x, y) => y.line! - x.line!)[0]?.id;
  return decls
    .slice()
    .sort((x, y) => x.line! - y.line!)
    .map((b) => ({ key: b.id, name: b.name, on: b.id === at, to: { level: 'code', lens: { path: b.file_path!, line: b.line! }, file: b.file_path! } }));
}

/**
 * The place a picked name goes to. The name on the path keeps what is below
 * it, so going up and down again comes back to the same code; any other
 * name starts afresh below its level.
 */
export function enter(spot: Spot, item: BandItem): Spot | null {
  if (!item.to) return null;
  const moved = { ...spot, ...item.to, toward: null, reason: undefined } as Spot;
  if (item.on) return moved;
  const level = item.to.level;
  const clear: Partial<Spot> =
    level === 'area'
      ? { drawn: null, component: null, folder: undefined, file: undefined, lens: null, contract: undefined, field: undefined }
      : level === 'service'
        ? { folder: undefined, file: undefined, lens: null, contract: undefined, field: undefined }
        : level === 'folder'
          ? { file: undefined, lens: null, contract: undefined, field: undefined }
          : { contract: undefined, field: undefined };
  return { ...moved, ...clear, ...item.to } as Spot;
}
