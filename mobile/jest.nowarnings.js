/* global beforeEach, afterEach */
// Any warning or error printed during a test fails it, so they get fixed instead of piling up.
// A test that expects one replaces console.warn or console.error itself.
const { format } = require('util');

let printed = [];
for (const level of ['warn', 'error']) {
  console[level] = (...args) => { printed.push(`console.${level}: ${format(...args)}\n${new Error().stack}`); };
}
beforeEach(() => { printed = []; });
afterEach(() => {
  const found = printed;
  printed = [];
  if (found.length) throw new Error(`${found.length} warning(s) during this test:\n\n${found[0].slice(0, 3000)}`);
});
