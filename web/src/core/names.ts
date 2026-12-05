/** The last part of a path-like name (a module path, `Kind/ns/name`); a scoped package name as written. */
export function shortName(name: string): string {
  const bare = name.replace(/\/+$/, '');
  if (bare.startsWith('@') || !bare.includes('/')) return name;
  const parts = bare.split('/');
  // A Go module's major version suffix (`.../example/v2`) names a version, not the module.
  return /^v[0-9]+$/.test(parts[parts.length - 1]) ? parts.slice(-2).join('/') : parts[parts.length - 1];
}
