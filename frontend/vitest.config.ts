import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// Live-API component tests (jsdom). Not part of `npm run build`.
export default defineConfig({
  plugins: [react()],
  test: { environment: "jsdom", testTimeout: 30000, include: ["src/__tests__/**/*.test.tsx"] },
});
