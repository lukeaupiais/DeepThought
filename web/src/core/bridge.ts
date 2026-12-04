/**
 * What the core needs from the place it runs in. The core never imports a
 * host's API; each shell (standalone, VS Code, ...) implements this.
 */
export interface HostBridge {
  /** Show a file at a line: an editor tab, a link, or a viewer. */
  openFile(path: string, line?: number | null): void;
  /** Whether openFile can really open code here (else the core shows the path). */
  readonly canOpenFiles: boolean;
  /** Where the host keeps small settings (view state, filters). */
  readonly storage: Pick<Storage, 'getItem' | 'setItem'>;
}
