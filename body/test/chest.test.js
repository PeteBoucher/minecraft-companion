const { test } = require('node:test')
const assert = require('node:assert/strict')
const { fakeWorld } = require('./fake-world')
const { deposit, withdraw } = require('../errands/deposit')

// Steve's inventory and a chest at 2, 65, 0, with just enough of mineflayer's window to move stacks.
function withChest (chest, mine = []) {
  const w = fakeWorld().ground()
  w.set(2, 65, 0, 'chest')
  const bot = w.bot
  const stacks = { chest: chest.map((s) => ({ ...s })), mine: mine.map((s) => ({ ...s })) }
  const move = (from, to, name, n) => {
    let left = n
    for (const s of stacks[from]) {
      if (s.name !== name || !left) continue
      const k = Math.min(s.count, left)
      s.count -= k
      left -= k
    }
    stacks[from] = stacks[from].filter((s) => s.count > 0)
    stacks[to].push({ name, type: name, count: n - left })
  }
  bot.registry.itemsByName = new Proxy({}, { get: (_, name) => ({ id: name, name }) })
  bot.inventory = { items: () => stacks.mine.map((s) => ({ ...s, type: s.name })) }
  bot.world = {}
  bot.pathfinder = { goto: async () => {}, setGoal: () => {}, stop: () => {} }
  const loaded = bot.blockAt
  bot.blockAt = (pos) => (Math.abs(pos.x) > 100 ? null : loaded(pos)) // mineflayer: null where not loaded
  bot.openContainer = async () => ({
    containerItems: () => stacks.chest.map((s) => ({ ...s, type: s.name })),
    withdraw: async (id, meta, n) => move('chest', 'mine', id, n),
    deposit: async (id, meta, n) => move('mine', 'chest', id, n),
    close: () => {}
  })
  return stacks
}

const count = (list, name) => list.filter((s) => s.name === name).reduce((n, s) => n + s.count, 0)

test('he takes only as many of the building block as asked, and nothing else', async () => {
  const stacks = withChest([{ name: 'cobblestone', count: 41 }, { name: 'glass', count: 15 }])
  const result = await withdraw({ x: 2, y: 65, z: 0, item: 'cobblestone', count: 16 })
  assert.equal(result.took, 16)
  assert.equal(count(stacks.mine, 'cobblestone'), 16)
  assert.equal(count(stacks.mine, 'glass'), 0)
  assert.equal(count(stacks.chest, 'cobblestone'), 25)
})

test('a chest with fewer than asked gives what it has', async () => {
  const stacks = withChest([{ name: 'cobblestone', count: 5 }])
  const result = await withdraw({ x: 2, y: 65, z: 0, item: 'cobblestone', count: 16 })
  assert.equal(result.took, 5)
  assert.equal(count(stacks.chest, 'cobblestone'), 0)
})

test('none there is a failure, said plainly', async () => {
  withChest([{ name: 'glass', count: 15 }])
  const result = await withdraw({ x: 2, y: 65, z: 0, item: 'cobblestone', count: 16 })
  assert.equal(result.ok, false)
  assert.match(result.message, /has no cobblestone/)
})

test('a chest that is not loaded near him is "far"', async () => {
  withChest([{ name: 'cobblestone', count: 5 }])
  const result = await withdraw({ x: 500, y: 65, z: 0, item: 'cobblestone', count: 5 })
  assert.equal(result.reason, 'far')
})

test('putting back only as many as came from the chest', async () => {
  const stacks = withChest([], [{ name: 'cobblestone', count: 20 }])
  const result = await deposit({ x: 2, y: 65, z: 0, items: ['cobblestone'], limit: { cobblestone: 16 } })
  assert.equal(result.stored.cobblestone, 16)
  assert.equal(count(stacks.mine, 'cobblestone'), 4)
})

test('a chest that is loaded but a long walk away is "far" too', async () => {
  withChest([{ name: 'cobblestone', count: 5 }])
  const w = require('../steve').bot
  const loaded = w.blockAt
  w.blockAt = (pos) => (pos.x === 60 ? { name: 'chest', position: pos } : loaded(pos))
  const result = await withdraw({ x: 60, y: 65, z: 0, item: 'cobblestone', count: 5 })
  assert.equal(result.reason, 'far')
})
