const test = require('node:test');
const assert = require('node:assert/strict');
test('sum of worker slots', () => {
  assert.equal([1, 2, 3].reduce((a, b) => a + b, 0), 6);
});
