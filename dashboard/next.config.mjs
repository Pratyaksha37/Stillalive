/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "standalone",
  async rewrites() {
    const api = process.env.STILLALIVE_API_URL || "http://localhost:8000";
    return [
      { source: "/api/:path*", destination: `${api}/api/:path*` },
      { source: "/p/:path*", destination: `${api}/p/:path*` },
    ];
  },
};

export default nextConfig;
