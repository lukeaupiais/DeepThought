import { describe, expect, it } from 'vitest';
import { shortNames, type Box } from './view';

const box = (name: string): Box => ({
  id: name,
  name,
  kind: 'go_module',
  group: 'package',
  root: name,
  manifest: null,
  files: 1,
  shared_name: false,
});

describe('short names', () => {
  it('keeps the last path part, more where two boxes would read the same', () => {
    const names = shortNames([
      box('github.com/acme/shop/orders'),
      box('github.com/acme/shop/billing/client'),
      box('github.com/acme/shop/orders/client'),
      box('github.com/acme/shop/registry/api'),
      box('components/server/'),
      box('@acme/dashboard'),
      box('worker'),
    ]);
    expect([...names.values()]).toEqual([
      'orders',
      'billing/client',
      'orders/client',
      'registry/api',
      'server',
      'dashboard',
      'worker',
    ]);
  });
});
