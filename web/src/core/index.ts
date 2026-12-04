// The visualizer core: everything a shell needs to host the viewer.
export { App, type AppProps } from './App';
export type { HostBridge } from './bridge';
export { Lens, type LensProps } from './Lens';
export { HttpGraphClient, type GraphClient, type Transport } from './client';
export * from './view';
