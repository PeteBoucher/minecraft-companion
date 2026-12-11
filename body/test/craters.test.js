const { test } = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { fakeWorld } = require('./fake-world')
const { groundBefore, planCrater } = require('../errands/craters')
const { protectZones } = require('../errands/protect')

// A field: grass on top of dirt, with a creeper's hole blown in it around (0, 64, 0).
function field () {
  const w = fakeWorld()
  for (let x = -10; x <= 10; x++) {
    for (let z = -10; z <= 10; z++) {
      for (let y = 58; y < 64; y++) w.set(x, y, z, 'dirt')
      w.set(x, 64, z, 'grass_block')
    }
  }
  const hole = []
  for (let x = -2; x <= 2; x++) {
    for (let z = -2; z <= 2; z++) {
      for (let y = 62; y <= 64; y++) {
        if (x * x + z * z + (y - 64) ** 2 <= 6.5) { w.set(x, y, z, 'air'); hole.push(`${x},${y},${z}`) }
      }
    }
  }
  return { w, hole }
}

test('a crater in a field is filled to the level of the grass around it, bottom up', () => {
  const { hole } = field()
  protectZones([])
  const cells = planCrater(new Vec3(0.5, 64.2, 0.5))
  assert.deepEqual(cells.map((c) => `${c.x},${c.y},${c.z}`).sort(), [...hole].sort())
  assert.ok(cells.every((c, i) => i === 0 || c.y >= cells[i - 1].y), 'lowest first')
})

test('the side of the crater next to a house is left for its owner', () => {
  const { w } = field()
  w.set(2, 65, 0, 'oak_planks')
  protectZones([])
  const cells = planCrater(new Vec3(0.5, 64.2, 0.5))
  assert.ok(cells.length > 0)
  assert.ok(cells.every((c) => Math.abs(c.x - 2) > 2 || Math.abs(c.y - 65) > 2 || Math.abs(c.z) > 2))
})

test('a blast that left no hole, or one under a roof, has nothing to fill', () => {
  field()
  const w = fakeWorld()
  for (let x = -10; x <= 10; x++) for (let z = -10; z <= 10; z++) w.set(x, 64, z, 'grass_block')
  protectZones([])
  assert.deepEqual(planCrater(new Vec3(0.5, 65, 0.5)), [])
  const { w: roofed } = field()
  for (let x = -10; x <= 10; x++) for (let z = -10; z <= 10; z++) roofed.set(x, 70, z, 'stone')
  protectZones([])
  assert.deepEqual(planCrater(new Vec3(0.5, 64.2, 0.5)), [])
})

test('on a hillside the fill follows the slope: no drop uphill, no shelf downhill', () => {
  const w = fakeWorld()
  const height = (x) => 64 + Math.floor(x / 2) // a stepped slope rising east
  for (let x = -12; x <= 12; x++) {
    for (let z = -12; z <= 12; z++) {
      for (let y = 52; y < height(x); y++) w.set(x, y, z, 'dirt')
      w.set(x, height(x), z, 'grass_block')
    }
  }
  const hole = new Set()
  for (let x = -3; x <= 3; x++) {
    for (let z = -3; z <= 3; z++) {
      for (let y = 60; y <= height(x); y++) {
        if (x * x + z * z + (y - 65) ** 2 <= 10) { w.set(x, y, z, 'air'); hole.add(`${x},${y},${z}`) } // a blast on the surface
      }
    }
  }
  protectZones([])
  const filled = new Set(planCrater(new Vec3(0.5, 65, 0.5)).map((c) => `${c.x},${c.y},${c.z}`))
  const missed = [...hole].filter((k) => !filled.has(k))
  const extra = [...filled].filter((k) => !hole.has(k))
  assert.ok(missed.length <= 2, `left unfilled: ${missed}`) // at most a block's step on the uphill rim
  assert.ok(extra.length <= 2, `filled above the slope: ${extra}`)
})

test('with the ground remembered from before the blast, exactly what it broke is filled', () => {
  const w = fakeWorld()
  const height = (x, z) => 64 + Math.floor(x / 2) + (z > 1 ? 2 : 0) // a terraced hill: no plane fits it
  for (let x = -12; x <= 12; x++) {
    for (let z = -12; z <= 12; z++) {
      for (let y = 52; y < height(x, z); y++) w.set(x, y, z, 'dirt')
      w.set(x, height(x, z), z, 'grass_block')
    }
  }
  protectZones([])
  const before = groundBefore(new Vec3(0.5, 65, 0.5))
  const hole = new Set()
  for (let x = -3; x <= 3; x++) {
    for (let z = -3; z <= 3; z++) {
      for (let y = 60; y <= height(x, z); y++) {
        if (x * x + z * z + (y - 65) ** 2 <= 10) { w.set(x, y, z, 'air'); hole.add(`${x},${y},${z}`) }
      }
    }
  }
  const filled = planCrater(new Vec3(0.5, 65, 0.5), before).map((c) => `${c.x},${c.y},${c.z}`)
  assert.deepEqual([...filled].sort(), [...hole].sort())
})
