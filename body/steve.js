// What Steve is and what he's doing right now, shared by every part of the body.
// `bot` is replaced each time he reconnects, so modules always go through steve.bot.

module.exports = {
  bot: null,
  fighting: null, // the mob Steve is fighting
  errand: null, // { item, targets: Set of block names, want, start, stop, ... } (see errands/index.js)
  swimming: false,
  retreating: false, // hurt: no fights until he's healed
  hands: null, // 'torch' or 'tool' while he's putting up a torch or digging: one thing in hand at a time
}
