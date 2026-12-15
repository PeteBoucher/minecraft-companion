// Making blocks from blocks (cobblestone -> cobblestone walls) at a stonecutter or a crafting table.
// The stonecutter makes any number, one for one; the table makes them in batches (6 walls from 6).

const steve = require('../steve')
const { walkWithinReach } = require('../moving')
const { sleep } = require('../util')
const { have } = require('../world')

const MAKE_RADIUS = 32 // a workstation "nearby"

// The workstation he'd use: a stonecutter if there's one nearby (any count, no batches), else a crafting table.
function workstation () {
  for (const name of ['stonecutter', 'crafting_table']) {
    const block = steve.bot.findBlock({ matching: steve.bot.registry.blocksByName[name].id, maxDistance: MAKE_RADIUS })
    if (block) return block
  }
  return null
}

// mineflayer has no stonecutter: put the input in, press each recipe button until the result is the
// one wanted (the order is the server's), then shift-click the result until the input runs out.
async function atStonecutter (block, input, output, count) {
  const win = await steve.bot.openBlock(block)
  try {
    const inputId = steve.bot.registry.itemsByName[input].id
    await steve.bot.transfer({
      window: win, itemType: inputId, metadata: null, count, sourceStart: win.inventoryStart, sourceEnd: win.inventoryEnd, destStart: 0, destEnd: 1
    })
    await sleep(300)
    let chosen = false
    for (let button = 0; button < 24 && !chosen; button++) {
      steve.bot._client.write('enchant_item', { windowId: win.id, enchantment: button })
      for (let i = 0; i < 10 && !chosen; i++) {
        await sleep(50)
        chosen = win.slots[1]?.name === output
      }
    }
    if (!chosen) return false
    for (let i = 0; i < count && win.slots[0] && win.slots[1]?.name === output; i++) {
      await steve.bot.clickWindow(1, 0, 1) // shift-click: as many as the input makes, into his bag
      await sleep(300) // the server sends the slots back
    }
    return true
  } finally {
    steve.bot.closeWindow(win) // any input left over comes back to his bag
    await sleep(300)
  }
}

// One batch at a time, each checked: asked for 3 at once, mineflayer made 1 and said nothing (with
// walls already in his bag and the blocks in two stacks). As many batches as `count` needs, or as
// his blocks allow.
async function atTable (block, output, count) {
  const item = steve.bot.registry.itemsByName[output]
  const target = have(output) + count
  while (have(output) < target) {
    const [recipe] = steve.bot.recipesFor(item.id, null, 1, block)
    if (!recipe) return
    const before = have(output)
    await steve.bot.craft(recipe, 1, block)
    for (let i = 0; i < 10 && have(output) === before; i++) await sleep(100)
    if (have(output) === before) return // the server didn't make it: stop rather than loop
  }
}

// {cmd: "make", item, from, count}: make at least `count` of item (a wall block) from `from` at the
// nearest stonecutter, else crafting table. -> {ok, made, at: "stonecutter" | "crafting_table"}, or
// {ok: false, reason: no_table | far | missing}
async function make (msg) {
  const output = String(msg.item || '')
  const input = String(msg.from || '')
  const count = Math.max(1, Number(msg.count) || 1)
  if (!steve.bot.registry.itemsByName[output] || !steve.bot.registry.itemsByName[input]) {
    return { ok: false, reason: 'missing', message: `he can't make ${output.replace(/_/g, ' ')}` }
  }
  if (!have(input)) return { ok: false, reason: 'missing', message: `he has no ${input.replace(/_/g, ' ')}` }
  const block = workstation()
  if (!block) return { ok: false, reason: 'no_table', message: 'there is no crafting table or stonecutter nearby' }
  try {
    await walkWithinReach(block.position)
  } catch (err) {
    return { ok: false, reason: 'far', message: `couldn't walk to the ${block.name.replace(/_/g, ' ')}` }
  }
  const before = have(output)
  try {
    const here = steve.bot.blockAt(block.position)
    if (here.name === 'stonecutter') await atStonecutter(here, input, output, Math.min(count, have(input)))
    else await atTable(here, output, count)
  } catch (err) {
    console.log(`[body] making ${output} at the ${block.name} failed: ${err.message}`)
  }
  await sleep(300)
  const made = have(output) - before
  console.log(`[body] made ${made} ${output} at the ${block.name}`)
  if (made <= 0) return { ok: false, reason: 'missing', message: `couldn't make ${output.replace(/_/g, ' ')}`, at: block.name }
  return { ok: true, made, at: block.name, message: `made ${made} ${output.replace(/_/g, ' ')} at the ${block.name.replace(/_/g, ' ')}` }
}

module.exports = { make, workstation }
