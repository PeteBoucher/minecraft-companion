const { test } = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { fakeWorld } = require('./fake-world')
const { groundBefore, planCrater } = require('../errands/craters')
const { protectZones } = require('../errands/protect')

const BLAST = new Vec3(0.5, 65, 0.5)
const key = (c) => `${c.x},${c.y},${c.z}`

// Ground from y 52 up to height(x, z), grass on top.
function land (height) {
  const w = fakeWorld()
  for (let x = -12; x <= 12; x++) {
    for (let z = -12; z <= 12; z++) {
      for (let y = 52; y < height(x, z); y++) w.set(x, y, z, 'dirt')
      w.set(x, height(x, z), z, 'grass_block')
    }
  }
  protectZones([])
  return w
}

// What he notes when he hears the blast, then the blast: a ball of ground blown away. The
// blocks it broke.
function blowUp (w) {
  const before = groundBefore(BLAST)
  const hole = new Set()
  for (const pos of before) {
    if (pos.x ** 2 + pos.z ** 2 + (pos.y - 64) ** 2 <= 8) { w.set(pos.x, pos.y, pos.z, 'air'); hole.add(key(pos)) }
  }
  return { before, hole }
}

test('a crater in a field is filled back to the grass around it, bottom up', () => {
  const w = land(() => 64)
  const { before, hole } = blowUp(w)
  const cells = planCrater(BLAST, before)
  assert.deepEqual(cells.map(key).sort(), [...hole].sort())
  assert.ok(cells.every((c, i) => i === 0 || c.y >= cells[i - 1].y), 'lowest first')
})

test('on a terraced hillside the fill is flush with the hill: no drop, no pits', () => {
  const w = land((x, z) => 64 + Math.floor(x / 2) + (z > 1 ? 2 : 0))
  const { before, hole } = blowUp(w)
  assert.deepEqual(planCrater(BLAST, before).map(key).sort(), [...hole].sort())
})

test('the side of the crater next to a house is left for its owner', () => {
  const w = land(() => 64)
  w.set(2, 65, 0, 'oak_planks')
  protectZones([]) // he sees the house
  const { before } = blowUp(w)
  const cells = planCrater(BLAST, before)
  assert.ok(cells.length > 0)
  assert.ok(cells.every((c) => Math.abs(c.x - 2) > 2 || Math.abs(c.y - 65) > 2 || Math.abs(c.z) > 2))
})

test('a blast that broke nothing, or one under a roof (a cave), has nothing to fill', () => {
  const w = land(() => 64)
  assert.deepEqual(planCrater(BLAST, groundBefore(BLAST)), [], 'nothing broken')
  for (let x = -12; x <= 12; x++) for (let z = -12; z <= 12; z++) w.set(x, 75, z, 'stone')
  const { before } = blowUp(w)
  assert.deepEqual(planCrater(BLAST, before), [], 'roofed over')
})
