import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { LoopProvider } from "./loop";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <LoopProvider>
      <App />
    </LoopProvider>
  </StrictMode>,
);
