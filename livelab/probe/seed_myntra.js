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
    // Photos and names like Flutterzon's catalogue (same Unsplash images), on flagged test products only.
    const kinds = [
      ['Levis', 'Slim Fit Jeans', '1541099649105-f69ad21f3246'], ['Nike', 'Air Running Sneakers', '1542291026-7eec264c27ff'],
      ['Puma', 'Crew Neck T-Shirt', '1521572267360-ee0c2909d518'], ['Adidas', 'Pullover Hoodie', '1556905055-8f358a7a47b2'],
      ['Fossil', 'Chronograph Watch', '1524805444758-089113d48a6d'], ['Ray-Ban', 'Aviator Sunglasses', '1511499767150-a48a237f0083'],
    ];
    const docs = await col.find({ _seed: true }).sort({ sellingPrice: 1 }).toArray();
    for (const [n, p] of docs.entries()) {
      const [brand, name, photo] = kinds[n % kinds.length];
      await col.updateOne({ _id: p._id }, { $set: {
        brand, title: `${name} (Style ${Math.floor(n / kinds.length) + 1})`, style_no: `sx${n}`,
        images: [{ url: `https://images.unsplash.com/photo-${photo}?w=600` }],
        bulletPoints: [{ point: 'Test data' }], specification: [{ point: 'Test data' }], gender: 'men', color: 'multi', stock: 100,
      } });
    }
    console.log(JSON.stringify({ ok: true, products: await col.countDocuments() }));
  }
  process.exit(0);
})().catch((e) => { console.log(JSON.stringify({ ok: false, error: e.message })); process.exit(1); });
