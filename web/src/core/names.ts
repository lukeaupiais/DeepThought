/** The last part of a path-like name (a module path, `Kind/ns/name`); a scoped package name as written. */
export function shortName(name: string): string {
  const bare = name.replace(/\/+$/, '');
  if (bare.startsWith('@') || !bare.includes('/')) return name;
  const parts = bare.split('/');
  // A Go module's major version suffix (`.../example/v2`) names a version, not the module.
  return /^v[0-9]+$/.test(parts[parts.length - 1]) ? parts.slice(-2).join('/') : parts[parts.length - 1];
}

/**
 * A part's name as a picture shows it: the repository's own name dropped
 * where the part's name starts with it (`shop-api` in shop reads `api`),
 * and the last folder of a folder path. Any repository, any language: the
 * rule only reads the two names.
 */
export function plainName(name: string, repo: string): string {
  const short = name.endsWith('/') || (!name.startsWith('@') && name.includes('/')) ? shortName(name) : name;
  const own = repo.toLowerCase();
  for (const sep of ['-', '_', '.']) {
    const prefix = own + sep;
    if (short.toLowerCase().startsWith(prefix) && short.length > prefix.length) return short.slice(prefix.length);
  }
  return short;
}
