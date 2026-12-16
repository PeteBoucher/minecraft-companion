const { test, beforeEach } = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const steve = require('../steve')
const { fakeWorld } = require('./fake-world')
const { treeOf, nextTree } = require('../errands/trees')
const { protectZones } = require('../errands/protect')
const { inTree } = require('../world')

const LOGS = ['oak_log', 'jungle_log']
const errand = () => ({ targets: new Set(LOGS) })

beforeEach(() => {
  steve.errand = errand()
})

test('a small oak is felled top down and replanted where its trunk stood', () => {
  fakeWorld().ground().tree(5, 0, 5)
  protectZones([]) // look for builds in this world
  const tree = treeOf(new Vec3(5, 65, 0))
  assert.equal(tree.why, undefined)
  assert.equal(tree.logs.length, 5)
  assert.deepEqual(tree.logs.map((p) => p.y), [69, 68, 67, 66, 65])
  assert.deepEqual(tree.base.map(String), [String(new Vec3(5, 65, 0))])
  for (const log of tree.logs) assert.ok(tree.stands.get(log.toString()), `somewhere to stand for ${log}`)
})

// From the tower: every log in reach of where he stands for it, and top down, never back up.
function assertTower (tree) {
  const { spot, height, levels } = tree.tower
  assert.equal(spot.y, tree.logs[tree.logs.length - 1].y, 'the pillar starts on the ground by the trunk')
  let last = Infinity
  for (const log of tree.logs) {
    const feet = levels.get(log.toString())
    assert.ok(feet >= spot.y && feet <= spot.y + height)
    assert.ok(feet <= last, 'he only ever comes down')
    last = feet
    const eyes = new Vec3(spot.x + 0.5, feet + 1.62, spot.z + 0.5)
    assert.ok(eyes.distanceTo(log.offset(0.5, 0.5, 0.5)) <= 4.3, `${log} in reach from ${feet}`)
  }
}

test('a trunk too tall to reach from the ground is felled from a tower beside it', () => {
  fakeWorld().ground().tree(5, 0, 12)
  protectZones([]) // look for builds in this world
  const tree = treeOf(new Vec3(5, 65, 0))
  assert.equal(tree.why, undefined)
  assert.equal(tree.stands, undefined)
  assert.equal(tree.logs.length, 12)
  assertTower(tree)
  assert.equal(tree.tower.height, 6, 'just high enough for the top log (at 76): eyes at 72.6, a block across')
})

test('a giant 2x2 jungle tree is felled from a tower, through its leaves', () => {
  fakeWorld().ground().tree(5, 0, 25, { wood: 'jungle_log', size: 2 })
  protectZones([]) // look for builds in this world
  const tree = treeOf(new Vec3(5, 65, 0))
  assert.equal(tree.logs.length, 100)
  assert.equal(tree.base.length, 4)
  assertTower(tree)
})

test('the tower stands on the ground beside the trunk, lower than its foot', () => {
  const w = fakeWorld().ground().tree(5, 0, 12)
  for (let dx = -2; dx <= 2; dx++) for (let dz = -2; dz <= 2; dz++) if (dx || dz) w.set(5 + dx, 64, dz, 'air').set(5 + dx, 63, dz, 'grass_block')
  protectZones([]) // look for builds in this world
  const tree = treeOf(new Vec3(5, 65, 0))
  assert.equal(tree.tower.spot.y, 64, 'a block down, in the dip')
  assert.equal(tree.tower.height, 7)
})

test('no tower where something solid hangs over every spot by the trunk', () => {
  const w = fakeWorld().ground().tree(5, 0, 12)
  for (let dx = -2; dx <= 2; dx++) for (let dz = -2; dz <= 2; dz++) if (dx || dz) w.set(5 + dx, 70, dz, 'jungle_leaves', { persistent: true })
  protectZones([]) // look for builds in this world
  assert.equal(treeOf(new Vec3(5, 65, 0)).why, 'too tall to reach from the ground or from a tower')
})

test('logs without natural leaves (a log cabin wall) are not a tree', () => {
  const w = fakeWorld().ground().tree(5, 0, 4, { leaves: false })
  protectZones([]) // look for builds in this world
  assert.equal(treeOf(new Vec3(5, 65, 0)).why, 'not a tree')
  // and leaves that a player placed don't make it one
  for (let dx = -1; dx <= 1; dx++) w.set(5 + dx, 69, 0, 'oak_leaves', { persistent: true })
  assert.equal(inTree(new Vec3(5, 65, 0)), false)
})

test('a tree next to something built is left alone', () => {
  const w = fakeWorld().ground().tree(5, 0, 5)
  protectZones([]) // look for builds in this world
  w.set(6, 65, 0, 'oak_planks')
  protectZones([]) // rescans for builds
  assert.equal(treeOf(new Vec3(5, 65, 0)).why, 'too close to something built')
})

test('a tree in a protected area is left alone', () => {
  fakeWorld().ground().tree(5, 0, 5)
  protectZones([{ x: 5, y: 65, z: 0, r: 4 }])
  assert.equal(treeOf(new Vec3(5, 65, 0)).why, 'too close to something built')
})

test('the tall trunk of a giant still counts as a tree: its leaves start high up', () => {
  fakeWorld().ground().tree(5, 0, 20, { wood: 'jungle_log' })
  protectZones([]) // look for builds in this world
  assert.equal(inTree(new Vec3(5, 65, 0)), true)
})

test('a giant nearby does not hide the tree behind it', () => {
  fakeWorld().ground().tree(4, 0, 25, { wood: 'jungle_log', size: 2 }).tree(14, 0, 5)
  protectZones([]) // look for builds in this world
  const skip = new Set()
  assert.equal(nextTree(errand(), skip, () => false).wood, 'oak_log', 'nothing to climb on: the one behind it')
  const tree = nextTree(errand(), skip, () => true)
  assert.equal(tree.wood, 'jungle_log', 'the nearer, from a tower')
  for (const log of tree.logs) skip.add(log.toString())
  assert.equal(nextTree(errand(), skip, () => true).wood, 'oak_log', 'then the one behind it')
})

test('only a tall tree, and nothing to climb on: none left, and how many blocks it takes', () => {
  fakeWorld().ground().tree(5, 0, 12)
  protectZones([]) // look for builds in this world
  const e = errand()
  assert.equal(nextTree(e, new Set(), () => false), null)
  assert.equal(e.climbNeed, 6)
  assert.equal(nextTree(e, new Set(), () => true).logs.length, 12)
})

test('no tree at all means none left', () => {
  fakeWorld().ground()
  protectZones([]) // look for builds in this world
  assert.equal(nextTree(errand(), new Set(), () => true), null)
})

test('a giant comes before bushes, but not before a proper tree nearer than it', () => {
  const w = fakeWorld().ground().tree(14, 0, 25, { wood: 'jungle_log', size: 2 })
  w.set(3, 65, 0, 'jungle_log').set(3, 66, 0, 'jungle_leaves').set(2, 65, 0, 'jungle_leaves') // a bush, nearer
  protectZones([]) // look for builds in this world
  assert.equal(nextTree(errand(), new Set(), () => true).logs.length, 100, 'the giant, not the bush')
  assert.equal(nextTree(errand(), new Set(), () => false).logs.length, 1, 'nothing to climb on: the bush')
  w.tree(-6, 0, 5)
  protectZones([])
  assert.equal(nextTree(errand(), new Set(), () => true).logs.length, 5, 'a proper tree nearer than the giant')
})
