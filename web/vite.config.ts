import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const unbundled = decodeURIComponent(new URL("./src/stubs/unbundled.ts", import.meta.url).pathname);

// Builds into the Python package so `interactloop serve` needs no Node at runtime.
// `npm run dev` proxies the API to a running `interactloop serve` on :8765.
export default defineConfig({
  plugins: [react()],
  // Mermaid's layouts for diagram kinds we never draw (see src/stubs/unbundled.ts).
  resolve: {
    alias: [{ find: /^(elkjs\/.*|cytoscape(-cose-bilkent|-fcose)?)$/, replacement: unbundled }],
  },
  build: { outDir: "../interactloop/app/static", emptyOutDir: true },
  server: { proxy: { "/api": "http://127.0.0.1:8765" } },
  test: { environment: "node" },
});
