import { cloudflareTest } from "@cloudflare/vitest-pool-workers";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [
    cloudflareTest({
      remoteBindings: false,
      wrangler: { configPath: "./wrangler.jsonc" },
      miniflare: {
        bindings: {
          ULTRON_AUTH_TOKEN: "test-edge-secret",
          GROQ_API_KEY: "",
          GEMINI_API_KEY: "",
          OPENROUTER_API_KEY: "",
        },
      },
    }),
  ],
});
