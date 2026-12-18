/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  output: "standalone",
  webpack(config, { dev }) {
    if (!dev) {
      config.plugins.push(
        new (require("webpack").NormalModuleReplacementPlugin)(
          /accountDataProviderDevelopment$/,
          require("path").resolve(__dirname, "lib/accountDataProviderProductionStub.ts")
        )
      );
    }
    return config;
  },
  async rewrites() {
    const apiTarget =
      process.env.API_PROXY_TARGET ||
      process.env.NEXT_PUBLIC_API_BASE_URL ||
      "http://127.0.0.1:8000";
    return [
      {
        source: "/api/:path*",
        destination: `${apiTarget.replace(/\/$/, "")}/api/:path*`,
      },
    ];
  },
  async headers() {
    const pageHeaders = [
      {
        key: "Cache-Control",
        value: "no-store, max-age=0, must-revalidate",
      },
    ];
    const privateHeaders = [
      { key: "X-Robots-Tag", value: "noindex, nofollow, noarchive" },
      {
        key: "Cache-Control",
        value: "private, no-store, max-age=0, must-revalidate",
      },
    ];

    return [
      { source: "/", headers: pageHeaders },
      { source: "/vision", headers: pageHeaders },
      { source: "/strategies", headers: pageHeaders },
      { source: "/research", headers: pageHeaders },
      { source: "/dashboard/:path*", headers: privateHeaders },
      { source: "/login", headers: privateHeaders },
      { source: "/register", headers: privateHeaders },
      { source: "/checkout/:path*", headers: privateHeaders },
      { source: "/verify-email", headers: privateHeaders },
      { source: "/api/:path*", headers: privateHeaders },
    ];
  },
};

module.exports = nextConfig;