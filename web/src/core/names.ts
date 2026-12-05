/** The last part of a path-like name (a module path, `Kind/ns/name`); a scoped package name as written. */
export function shortName(name: string): string {
  const bare = name.replace(/\/+$/, '');
  return bare.startsWith('@') || !bare.includes('/') ? name : bare.slice(bare.lastIndexOf('/') + 1);
}
