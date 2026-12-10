import type { NextConfig } from "next";

const backend = process.env.BACKEND_URL ?? "http://127.0.0.1:8000";

// The browser talks to one origin, so the backend needs no CORS.
const config: NextConfig = {
  rewrites: async () => [{ source: "/api/:path*", destination: `${backend}/api/:path*` }],
};
export default config;
