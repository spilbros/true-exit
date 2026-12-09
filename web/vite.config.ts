import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [tailwindcss()],
  server: {
    // Local dev without Docker: run the API on :8000 (uvicorn app.main:app).
    proxy: { "/api": "http://localhost:8000" },
  },
});
