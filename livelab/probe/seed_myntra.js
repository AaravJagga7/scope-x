#!/usr/bin/env node
/* Test products for the local Myntra database. node seed_myntra.js [seed|cleanup]
   Only documents flagged _seed are ever written or removed. */
const path = require('path');
const mongoose = require(path.join(__dirname, '../../MyntraClone/node_modules/mongoose'));
const URI = process.env.MYNTRA_DB_URI || 'mongodb://127.0.0.1:27017/myntra';
(async () => {
  await mongoose.connect(URI);
  const col = mongoose.connection.db.collection('myntraproducts');
  if (process.argv[2] === 'cleanup') {
    console.log(JSON.stringify({ ok: true, removed: (await col.deleteMany({ _seed: true })).deletedCount }));
  } else {
    if ((await col.countDocuments()) === 0) {
      await col.insertMany(Array.from({ length: 60 }, (_, i) => ({
        _seed: true, brand: 'Roadster', title: `Test Apparel ${i}`, sellingPrice: 499 + i, mrp: 999 + i, size: 'M',
        category: 'men', productDetails: 'SCOPE-X seed product', material: 'Cotton', quantity: 100,
      })));
    }
    console.log(JSON.stringify({ ok: true, products: await col.countDocuments() }));
  }
  process.exit(0);
})().catch((e) => { console.log(JSON.stringify({ ok: false, error: e.message })); process.exit(1); });
