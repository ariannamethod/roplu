'use strict';

module.exports = function freeSlots(resources) {
  return resources.filter(resource => resource.state === 'FREE').length;
};
