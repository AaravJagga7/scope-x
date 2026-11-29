#!/usr/bin/env node
/**
 * Live Lab load-test dataset (Task F5).
 *
 * Everything the load generator WRITES goes to records created here, all clearly marked:
 *   users:    email ends with @loadtest.scopex.invalid, field scopexLoadTest: true
 *   products: category "ScopeX Load Test", field scopexLoadTest: true (incl. one flash-sale item)
 *   orders:   created by those users only (userId in the test-user set)
 * Real products are only ever READ (browse/search/view). `cleanup` removes all of the above
 * and pulls test products out of any real user's cart/wishlist/etc.
 *
 * Usage: node livelab/load/testdata.js <seed|status|cleanup|reset-flash> [--users N] [--flash-stock N]
 * Env:   MONGODB_URI (default mongodb://127.0.0.1:27017/flutterzon)
 * Output: one JSON line on stdout.
 */
'use strict';

const path = require('path');
const SERVER = path.resolve(__dirname, '..', '..', 'amazon-clone', 'flutterzon_bloc', 'server');
const mongoose = require(path.join(SERVER, 'node_modules', 'mongoose'));
const bcrypt = require(path.join(SERVER, 'node_modules', 'bcryptjs'));

const URI = process.env.MONGODB_URI || 'mongodb://127.0.0.1:27017/flutterzon';
const DOMAIN = '@loadtest.scopex.invalid';
const EMAIL_RE = /@loadtest\.scopex\.invalid$/;
const CATEGORY = 'ScopeX Load Test';
const PASSWORD = 'loadtest-123';
const N_PRODUCTS = 20;
const FLASH_NAME = 'LoadTest Flash Deal';

function arg(name, def) {
  const i = process.argv.indexOf(name);
  return i > 0 ? Number(process.argv[i + 1]) : def;
}

async function testUserIds(db) {
  const users = await db.collection('users').find({ email: EMAIL_RE }, { projection: { _id: 1 } }).toArray();
  return users.map((u) => u._id);
}

async function status(db) {
  const ids = await testUserIds(db);
  const idStrs = ids.map(String);
  const products = db.collection('products');
  const realStock = await products.aggregate([
    { $match: { scopexLoadTest: { $ne: true }, category: { $ne: CATEGORY } } },
    { $group: { _id: null, n: { $sum: 1 }, stock: { $sum: '$quantity' } } },
  ]).toArray();
  const flash = await products.findOne({ scopexLoadTest: true, name: FLASH_NAME });
  return {
    test_users: ids.length,
    test_products: await products.countDocuments({ $or: [{ scopexLoadTest: true }, { category: CATEGORY }] }),
    test_orders: await db.collection('orders').countDocuments({ userId: { $in: idStrs } }),
    flash_item: flash ? { id: String(flash._id), stock: flash.quantity } : null,
    // Evidence that real data is untouched: compare before/after a run.
    real_users: await db.collection('users').countDocuments({ email: { $not: EMAIL_RE } }),
    real_orders: await db.collection('orders').countDocuments({ userId: { $nin: idStrs } }),
    real_products: realStock[0] ? realStock[0].n : 0,
    real_stock_total: realStock[0] ? realStock[0].stock : 0,
  };
}

async function seed(db, nUsers, flashStock) {
  const hash = await bcrypt.hash(PASSWORD, 8); // same cost as the app's signup
  const users = db.collection('users');
  for (let i = 0; i < nUsers; i++) {
    const email = `lt-${String(i).padStart(4, '0')}${DOMAIN}`;
    // Every run starts with empty test carts (a sold-out flash item left in a cart would make
    // that user's next orders fail and distort the next run).
    await users.updateOne({ email }, {
      $setOnInsert: { email, name: `Load Test ${i}`, password: hash, address: '1 Load Test Lane', type: 'user',
        saveForLater: [], wishList: [], scopexLoadTest: true, __v: 0 },
      $set: { cart: [], keepShoppingFor: [] },
    }, { upsert: true });
  }
  const products = db.collection('products');
  for (let i = 0; i < N_PRODUCTS; i++) {
    const name = `LoadTest Item ${String(i).padStart(2, '0')}`;
    await products.updateOne({ name, scopexLoadTest: true }, {
      $setOnInsert: { name, description: 'SCOPE-X load-test product (safe to delete)', images: ['loadtest'],
        price: 10 + i, category: CATEGORY, ratings: [], scopexLoadTest: true, __v: 0 },
      $set: { quantity: 1000000000 },
    }, { upsert: true });
  }
  await products.updateOne({ name: FLASH_NAME, scopexLoadTest: true }, {
    $setOnInsert: { name: FLASH_NAME, description: 'SCOPE-X flash-sale test item (limited stock)', images: ['loadtest'],
      price: 99, category: CATEGORY, ratings: [], scopexLoadTest: true, __v: 0 },
    $set: { quantity: flashStock },
  }, { upsert: true });
  const p = await products.find({ scopexLoadTest: true }, { projection: { _id: 1, name: 1 } }).toArray();
  return {
    password: PASSWORD,
    users: Array.from({ length: nUsers }, (_, i) => `lt-${String(i).padStart(4, '0')}${DOMAIN}`),
    products: p.filter((x) => x.name !== FLASH_NAME).map((x) => String(x._id)),
    flash_product: String(p.find((x) => x.name === FLASH_NAME)._id),
    flash_stock: flashStock,
  };
}

async function cleanup(db) {
  const ids = await testUserIds(db);
  const idStrs = ids.map(String);
  const prodIds = (await db.collection('products').find({ $or: [{ scopexLoadTest: true }, { category: CATEGORY }] },
    { projection: { _id: 1 } }).toArray()).map((p) => p._id);
  const orders = await db.collection('orders').deleteMany({ userId: { $in: idStrs } });
  // A real user could have added a test product while browsing: take it back out.
  const pulled = await db.collection('users').updateMany({ email: { $not: EMAIL_RE } }, {
    $pull: { cart: { 'product._id': { $in: prodIds } }, saveForLater: { 'product._id': { $in: prodIds } },
      keepShoppingFor: { 'product._id': { $in: prodIds } }, wishList: { 'product._id': { $in: prodIds } } },
  });
  const products = await db.collection('products').deleteMany({ _id: { $in: prodIds } });
  const users = await db.collection('users').deleteMany({ _id: { $in: ids } });
  return { deleted_orders: orders.deletedCount, deleted_products: products.deletedCount,
    deleted_users: users.deletedCount, real_users_touched: pulled.modifiedCount };
}

(async () => {
  const cmd = process.argv[2];
  await mongoose.connect(URI, { serverSelectionTimeoutMS: 5000 });
  const db = mongoose.connection.db;
  let out;
  try {
    if (cmd === 'seed') out = { ...(await seed(db, arg('--users', 50), arg('--flash-stock', 200))), status: await status(db) };
    else if (cmd === 'status') out = await status(db);
    else if (cmd === 'cleanup') out = { ...(await cleanup(db)), status: await status(db) };
    else if (cmd === 'reset-flash') {
      await db.collection('products').updateOne({ name: FLASH_NAME, scopexLoadTest: true }, { $set: { quantity: arg('--flash-stock', 200) } });
      out = await status(db);
    } else throw new Error(`unknown command ${cmd}`);
    process.stdout.write(JSON.stringify({ ok: true, ...out }) + '\n');
  } catch (e) {
    process.stdout.write(JSON.stringify({ ok: false, error: e.message }) + '\n');
    process.exitCode = 1;
  } finally {
    await mongoose.disconnect();
  }
})();
