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

test('a trunk too tall to reach from the ground is left alone, never half felled', () => {
  fakeWorld().ground().tree(5, 0, 12)
  protectZones([]) // look for builds in this world
  const tree = treeOf(new Vec3(5, 65, 0))
  assert.equal(tree.why, 'too tall to reach from the ground')
  assert.equal(tree.logs.length, 12)
})

test('a giant 2x2 jungle tree is too big', () => {
  fakeWorld().ground().tree(5, 0, 25, { wood: 'jungle_log', size: 2 })
  protectZones([]) // look for builds in this world
  assert.equal(treeOf(new Vec3(5, 65, 0)).why, 'too big')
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

test('a giant nearby does not hide the small tree behind it', () => {
  fakeWorld().ground().tree(4, 0, 25, { wood: 'jungle_log', size: 2 }).tree(14, 0, 5)
  protectZones([]) // look for builds in this world
  const skip = new Set()
  const tree = nextTree(errand(), skip)
  assert.ok(tree, 'found a tree')
  assert.equal(tree.wood, 'oak_log')
  assert.ok(skip.has(new Vec3(4, 80, 0).toString()), 'the whole giant is skipped, not just the log he looked at')
})

test('no tree he can fell means none left', () => {
  fakeWorld().ground().tree(5, 0, 12)
  protectZones([]) // look for builds in this world
  assert.equal(nextTree(errand(), new Set()), null)
})
