import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { StudioRoot } from "./App";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <StudioRoot />
  </StrictMode>,
);
