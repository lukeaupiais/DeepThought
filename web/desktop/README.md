# DeepThought viewer on the desktop

The [DeepThought viewer](../README.md) in its own window. It starts its own
view service (`deepthought-graph view` on a free loopback port), shows the
viewer, and stops the service when the window closes. The page runs with no
Node access. Only editor and file links (for example `vscode://file/...`)
leave the window, through the system's handler.

## Run

Build the viewer app first (`npm run build` in `web/`), then:

```bash
cd web/desktop
npm ci
npm start -- --plans path/to/plans     # --plans is optional
```

It needs the `deepthought-graph` command and the `DEEPTHOUGHT_NEO4J_*`
settings in its environment. Set `DEEPTHOUGHT_GRAPH` to use another
executable, or pass `--url http://127.0.0.1:8765/` to show a view service
that is already running.

## Test

`npm test` checks the service start-up, settings and link rules with a
stand-in command; it needs no Electron download
(`ELECTRON_SKIP_BINARY_DOWNLOAD=1 npm ci`).
