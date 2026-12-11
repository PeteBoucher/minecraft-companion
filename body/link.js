// The link to the brain: newline-delimited JSON over TCP. See commands.js for the messages.

const net = require('net')

const brains = new Set()

function emit (event) {
  const line = JSON.stringify(event) + '\n'
  for (const sock of brains) sock.write(line)
}

// Listen for the brain; every message it sends goes to onMessage.
function serve (port, host, onMessage, onListening) {
  net.createServer((sock) => {
    brains.add(sock)
    console.log('[body] brain connected')
    let buf = ''
    sock.on('data', (chunk) => {
      buf += chunk
      let i
      while ((i = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, i).trim()
        buf = buf.slice(i + 1)
        if (!line) continue
        let msg
        try { msg = JSON.parse(line) } catch (e) { console.log('[body] bad message', line); continue }
        onMessage(msg).catch((e) => console.log('[body] command failed', e.message))
      }
    })
    sock.on('close', () => brains.delete(sock))
    sock.on('error', () => brains.delete(sock))
  }).listen(port, host, onListening)
}

module.exports = { emit, serve }
