#!/usr/bin/env node
/* Trivial server used to calibrate the prober: node control.js <port> <bytes> */
const body = Buffer.alloc(Number(process.argv[3] || 1000), 97);
require('http').createServer((_req, res) => res.end(body)).listen(Number(process.argv[2]), '127.0.0.1', () => console.log('ready'));
