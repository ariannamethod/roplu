'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const freeSlots = require('./capacity.cjs');

test('only explicitly free slots count as available', () => {
  const resources = ['FREE', 'LEASED', 'HOLD', 'FREE', 'UNKNOWN'].map(state => ({ state }));
  assert.equal(freeSlots(resources), 2);
});

test('empty inventory has no capacity', () => {
  assert.equal(freeSlots([]), 0);
});
