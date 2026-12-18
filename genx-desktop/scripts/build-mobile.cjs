const fs = require('node:fs');
const path = require('node:path');
const esbuild = require('esbuild');

const root = path.resolve(__dirname, '..');
const oneSignalConfigPath = path.join(root, 'mobile', 'onesignal.config.json');
const oneSignalConfig = JSON.parse(fs.readFileSync(oneSignalConfigPath, 'utf8'));

if (typeof oneSignalConfig.appId !== 'string') {
  throw new TypeError(`${oneSignalConfigPath} must contain a string appId`);
}

esbuild.buildSync({
  absWorkingDir: root,
  entryPoints: ['mobile/src/bootstrap.ts'],
  bundle: true,
  platform: 'browser',
  target: ['es2020'],
  outfile: 'mobile-web/bootstrap.js',
  define: {
    __ONESIGNAL_APP_ID__: JSON.stringify(oneSignalConfig.appId),
    __PRODUCTION_URL__: JSON.stringify('https://genx.vortech.markets'),
  },
});
