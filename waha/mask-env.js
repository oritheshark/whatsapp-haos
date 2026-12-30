// Build-time patch: WAHA's GET /api/server/environment (shown in the dashboard)
// returns environment variables as-is, including keys and passwords.
// Replace secret-looking values with "***". Fails the build if WAHA's code
// changed, so an update can't silently drop the protection.
const fs = require('fs');
const file = '/app/dist/api/server.controller.js';
const src = fs.readFileSync(file, 'utf8');
const needle = 'map.set(key, result[key]);';
const count = src.split(needle).length - 1;
if (count !== 1) {
  console.error(`mask-env: expected 1 match in ${file}, found ${count}; WAHA changed, update the patch`);
  process.exit(1);
}
const patched = src.replace(
  needle,
  "map.set(key, /(KEY|PASS|SECRET|TOKEN|CREDENTIAL|_URL)/i.test(key) ? '***' : result[key]);",
);
fs.writeFileSync(file, patched);
console.log('mask-env: secrets hidden in /api/server/environment');
