/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  // Set NEXT_DIST_DIR to build somewhere other than .next (e.g. while another server serves from .next).
  distDir: process.env.NEXT_DIST_DIR || ".next",
};
export default nextConfig;
