const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const frontendRoot = path.resolve(__dirname, '..', '..', 'genx-website-production-v3', 'frontend');
const nextCli = path.join(frontendRoot, 'node_modules', 'next', 'dist', 'bin', 'next');
const standaloneRoot = path.join(frontendRoot, '.next', 'standalone');
const backendOrigin = process.env.GENX_API_ORIGIN || 'https://genx.vortech.markets';

if (!fs.existsSync(nextCli)) {
  throw new Error(`Production-v3 frontend dependencies are missing: ${nextCli}`);
}

const build = spawnSync(process.execPath, [nextCli, 'build'], {
  cwd: frontendRoot,
  env: {
    ...process.env,
    API_PROXY_TARGET: backendOrigin,
    NEXT_PUBLIC_API_BASE_URL: backendOrigin,
    NEXT_PUBLIC_API_BASE: backendOrigin,
  },
  stdio: 'inherit',
});

if (build.error) throw build.error;
if (build.status !== 0) {
  throw new Error(`Production-v3 frontend build failed with exit code ${build.status}`);
}

if (!fs.existsSync(path.join(standaloneRoot, 'server.js'))) {
  throw new Error('Next.js did not produce the standalone server entry point');
}

const standaloneModules = path.join(standaloneRoot, 'node_modules');
if (!fs.existsSync(path.join(standaloneModules, 'next', 'package.json'))) {
  throw new Error('Next.js standalone output is missing its runtime dependencies');
}
fs.cpSync(standaloneModules, path.join(standaloneRoot, 'runtime-modules'), { recursive: true });

for (const [source, destination] of [
  [path.join(frontendRoot, '.next', 'static'), path.join(standaloneRoot, '.next', 'static')],
  [path.join(frontendRoot, 'public'), path.join(standaloneRoot, 'public')],
]) {
  if (fs.existsSync(source)) {
    fs.cpSync(source, destination, { recursive: true });
  }
}

console.log(`Prepared local frontend from ${frontendRoot}`);
