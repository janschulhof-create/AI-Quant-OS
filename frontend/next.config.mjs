/** Production: static export served by the FastAPI backend on the same origin (no CORS, strict CSP).
 *  `next dev`: no export; /api is forwarded to a locally running `aiq api`. */
const dev = process.env.NODE_ENV === "development";

const nextConfig = {
  ...(dev ? {} : { output: "export" }),
  trailingSlash: true,
  images: { unoptimized: true },
  poweredByHeader: false,
  reactStrictMode: true,
  ...(dev ? { async rewrites() { return [{ source: "/api/:path*", destination: "http://127.0.0.1:8000/api/:path*" }]; } } : {}),
};
export default nextConfig;
