// What Steve is and what he's doing right now, shared by every part of the body.
// `bot` is replaced each time he reconnects, so modules always go through steve.bot.

module.exports = {
  bot: null,
  following: null, // username Steve follows; resumed after a fight or a show-and-tell
  showing: null, // { pos, username, until }: walked over to a find, waiting for the player
  fighting: null, // the mob Steve is fighting
  errand: null, // { item, targets: Set of block names, want, start, stop, ... } (see errands/index.js)
  swimming: false,
  retreating: false, // hurt: no fights until he's healed
}
