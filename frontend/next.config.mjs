/** Static export: `npm run build` writes frontend/out, which FastAPI serves at http://localhost:8000 */
const nextConfig = { output: "export", images: { unoptimized: true }, reactStrictMode: false };
export default nextConfig;
