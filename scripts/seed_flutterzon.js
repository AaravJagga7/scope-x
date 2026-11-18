#!/usr/bin/env node
/**
 * Realistic Data Seeder for Flutterzon (SCOPE-X Task F2)
 *
 * Populates MongoDB with:
 * - Admin and standard customer accounts (password: 123456)
 * - 20 benchmark customer users
 * - 540 realistic products across 9 categories (60 products / category)
 * - Ratings on products for realistic Deal of the Day & average reviews
 * - Pre-populated carts and save-for-later items
 * - 25 realistic orders across delivery stages (Received -> Delivered)
 * - 4-image promotional offer cards for the home screen
 */

const path = require("path");
const SERVER_DIR = path.resolve(__dirname, "../amazon-clone/flutterzon_bloc/server");

// Ensure node_modules from server/ can be resolved
module.paths.unshift(path.join(SERVER_DIR, "node_modules"));

const mongoose = require("mongoose");
const bcrypt = require("bcryptjs");

const User = require(path.join(SERVER_DIR, "model/user"));
const { Product } = require(path.join(SERVER_DIR, "model/product"));
const Order = require(path.join(SERVER_DIR, "model/order"));
const FourImagesOffer = require(path.join(SERVER_DIR, "model/four_images_offer"));

const MONGODB_URI =
  process.env.MONGODB_URI ||
  process.env.DATABASE_URL ||
  "mongodb://127.0.0.1:27017/flutterzon";

const CATEGORIES = [
  "Mobiles",
  "Fashion",
  "Electronics",
  "Home",
  "Beauty",
  "Appliances",
  "Grocery",
  "Books",
  "Essentials",
];

const CATEGORY_CATALOG = {
  Mobiles: [
    { prefix: "Apple iPhone 15 Pro", prices: [129900, 139900, 159900], img: "https://images.unsplash.com/photo-1695048133142-1a20484d2569?w=600" },
    { prefix: "Samsung Galaxy S24 Ultra", prices: [119999, 129999], img: "https://images.unsplash.com/photo-1610945415295-d9bbf067e59c?w=600" },
    { prefix: "OnePlus 12 5G", prices: [64999, 69999], img: "https://images.unsplash.com/photo-1598327105666-5b89351aff97?w=600" },
    { prefix: "Google Pixel 8 Pro", prices: [93999, 102999], img: "https://images.unsplash.com/photo-1598327105666-5b89351aff97?w=600" },
    { prefix: "Xiaomi 14 Ultra", prices: [79999, 89999], img: "https://images.unsplash.com/photo-1511707171634-5f897ff02aa9?w=600" },
    { prefix: "Realme GT 6T", prices: [30999, 32999], img: "https://images.unsplash.com/photo-1580910051074-3eb694886505?w=600" },
  ],
  Fashion: [
    { prefix: "Levi's Men's 511 Slim Fit Jeans", prices: [2499, 2899], img: "https://images.unsplash.com/photo-1542272604-780c96856592?w=600" },
    { prefix: "Nike Air Max 270 Sneakers", prices: [10995, 12495], img: "https://images.unsplash.com/photo-1542291026-7eec264c27ff?w=600" },
    { prefix: "Puma Men Graphic Crew T-Shirt", prices: [899, 1199], img: "https://images.unsplash.com/photo-1521572267360-ee0c2909d518?w=600" },
    { prefix: "Adidas Originals Trefoil Hoodie", prices: [4599, 5299], img: "https://images.unsplash.com/photo-1556905055-8f358a7a47b2?w=600" },
    { prefix: "Fossil Grant Chronograph Watch", prices: [9995, 11995], img: "https://images.unsplash.com/photo-1524805444758-089113d48a6d?w=600" },
    { prefix: "Ray-Ban Aviator Classic Sunglasses", prices: [7590, 8990], img: "https://images.unsplash.com/photo-1511499767150-a48a237f0083?w=600" },
  ],
  Electronics: [
    { prefix: "Sony WH-1000XM5 Wireless Headphones", prices: [26990, 29990], img: "https://images.unsplash.com/photo-1505740420928-5e560c06d30e?w=600" },
    { prefix: "Apple MacBook Air M3 16GB", prices: [114900, 134900], img: "https://images.unsplash.com/photo-1517336714731-489689fd1ca8?w=600" },
    { prefix: "Dell XPS 13 OLED Laptop", prices: [139990, 159990], img: "https://images.unsplash.com/photo-1593642632823-8f785ba67e45?w=600" },
    { prefix: "iPad Air 11-inch M2", prices: [59900, 69900], img: "https://images.unsplash.com/photo-1544244015-0df4b3ffc6b0?w=600" },
    { prefix: "Kindle Paperwhite 16GB", prices: [14999, 16999], img: "https://images.unsplash.com/photo-1592496431122-2349e0fbc666?w=600" },
    { prefix: "Bose SoundLink Flex Bluetooth Speaker", prices: [13900, 15900], img: "https://images.unsplash.com/photo-1608043152269-423dbba4e7e1?w=600" },
  ],
  Home: [
    { prefix: "Dyson V12 Detect Slim Vacuum", prices: [45900, 49900], img: "https://images.unsplash.com/photo-1558317374-067fb5f30001?w=600" },
    { prefix: "Philips Smart Wi-Fi LED Bulb 9W", prices: [699, 1299], img: "https://images.unsplash.com/photo-1550524514-9636edd119a8?w=600" },
    { prefix: "Wakefit Orthopedic Memory Foam Mattress", prices: [10499, 14999], img: "https://images.unsplash.com/photo-1505693416388-ac5ce068fe85?w=600" },
    { prefix: "Milton Thermosteel Flip Lid Flask 1L", prices: [899, 1149], img: "https://images.unsplash.com/photo-1602143407151-7111542de6e8?w=600" },
    { prefix: "Solimo Microfibre Reversible Comforter", prices: [1499, 1899], img: "https://images.unsplash.com/photo-1584100936595-c0654b55a2e2?w=600" },
    { prefix: "Prestige Iris 750W Mixer Grinder", prices: [3299, 3899], img: "https://images.unsplash.com/photo-1574269909862-7e1d70bb8078?w=600" },
  ],
  Beauty: [
    { prefix: "L'Oreal Paris Revitalift Hyaluronic Serum", prices: [799, 999], img: "https://images.unsplash.com/photo-1620916566398-39f1143ab7be?w=600" },
    { prefix: "Cetaphil Gentle Skin Cleanser 500ml", prices: [949, 1199], img: "https://images.unsplash.com/photo-1556228720-195a672e8a03?w=600" },
    { prefix: "Neutrogena Ultra Sheer Dry-Touch Sunscreen", prices: [580, 675], img: "https://images.unsplash.com/photo-1598440947619-2c35fc9aa908?w=600" },
    { prefix: "Maybelline New York Colossal Mascara", prices: [349, 449], img: "https://images.unsplash.com/photo-1512496015851-a90fb38ba796?w=600" },
    { prefix: "Minimalist 10% Niacinamide Face Serum", prices: [569, 599], img: "https://images.unsplash.com/photo-1608248597359-524451000b2a?w=600" },
    { prefix: "The Body Shop British Rose Shower Gel", prices: [695, 845], img: "https://images.unsplash.com/photo-1535585209827-a15fcdbc4c2d?w=600" },
  ],
  Appliances: [
    { prefix: "LG 1.5 Ton 5 Star AI Dual Inverter Split AC", prices: [44990, 48990], img: "https://images.unsplash.com/photo-1626806787461-102c1bfaaea1?w=600" },
    { prefix: "Samsung 253L 3 Star Frost Free Refrigerator", prices: [25990, 28990], img: "https://images.unsplash.com/photo-1584992236310-6edddc08acff?w=600" },
    { prefix: "Bosch 7 kg 5 Star Inverter Washing Machine", prices: [31990, 34990], img: "https://images.unsplash.com/photo-1626806787461-102c1bfaaea1?w=600" },
    { prefix: "IFB 24L Convection Microwave Oven", prices: [13490, 15990], img: "https://images.unsplash.com/photo-1585515320310-259814833e62?w=600" },
    { prefix: "Kent Grand RO Water Purifier 8L", prices: [14999, 17499], img: "https://images.unsplash.com/photo-1541888946425-d0fbb186c5f7?w=600" },
    { prefix: "Morphy Richards 24L Oven Toaster Griller", prices: [6899, 7999], img: "https://images.unsplash.com/photo-1585515320310-259814833e62?w=600" },
  ],
  Grocery: [
    { prefix: "Tata Salt Vacuum Evaporated Iodised Salt 1kg", prices: [28, 30], img: "https://images.unsplash.com/photo-1589367920969-ab8e050bbb04?w=600" },
    { prefix: "Fortune Sunlite Refined Sunflower Oil 5L", prices: [675, 749], img: "https://images.unsplash.com/photo-1474979266404-7eaacbcd87c5?w=600" },
    { prefix: "Daawat Rozana Super Basmati Rice 5kg", prices: [389, 449], img: "https://images.unsplash.com/photo-1586201375761-83865001e31c?w=600" },
    { prefix: "Nescafe Classic Instant Coffee 200g Jar", prices: [595, 660], img: "https://images.unsplash.com/photo-1514432324607-a09d9b4aefdd?w=600" },
    { prefix: "Aashirvaad Superior MP Sharbati Atta 10kg", prices: [525, 599], img: "https://images.unsplash.com/photo-1509440159596-0249088772ff?w=600" },
    { prefix: "Kellogg's Corn Flakes Original 1.2kg", prices: [375, 420], img: "https://images.unsplash.com/photo-1525351484163-7529414344d8?w=600" },
  ],
  Books: [
    { prefix: "Atomic Habits by James Clear", prices: [489, 599], img: "https://images.unsplash.com/photo-1544716278-ca5e3f4abd8c?w=600" },
    { prefix: "The Psychology of Money by Morgan Housel", prices: [299, 399], img: "https://images.unsplash.com/photo-1512820790803-83ca734da794?w=600" },
    { prefix: "Ikigai: Japanese Secret to a Long and Happy Life", prices: [349, 450], img: "https://images.unsplash.com/photo-1544947950-fa07a98d237f?w=600" },
    { prefix: "Designing Data-Intensive Applications by Martin Kleppmann", prices: [1890, 2299], img: "https://images.unsplash.com/photo-1532012164546-f432f2e3777f?w=600" },
    { prefix: "Sapiens: A Brief History of Humankind", prices: [420, 550], img: "https://images.unsplash.com/photo-1497633762265-9d179a990aa6?w=600" },
    { prefix: "Thinking, Fast and Slow by Daniel Kahneman", prices: [499, 699], img: "https://images.unsplash.com/photo-1524995997946-a1c2e315a42f?w=600" },
  ],
  Essentials: [
    { prefix: "Dettol Liquid Handwash Refill 1500ml", prices: [249, 299], img: "https://images.unsplash.com/photo-1584308666744-24d5c474f2ae?w=600" },
    { prefix: "Ariel Matic Front Load Detergent 4kg", prices: [949, 1099], img: "https://images.unsplash.com/photo-1610557892470-55d9e80c0bce?w=600" },
    { prefix: "Colgate Total Clean Mint Toothpaste 300g (Pack of 2)", prices: [289, 340], img: "https://images.unsplash.com/photo-1559599101-f09722fb4948?w=600" },
    { prefix: "Duracell Ultra Alkaline AA Batteries (Pack of 8)", prices: [340, 399], img: "https://images.unsplash.com/photo-1619725002198-6a689b72f41d?w=600" },
    { prefix: "Origami So Soft 3 Ply Toilet Paper (Pack of 12 Rolls)", prices: [450, 540], img: "https://images.unsplash.com/photo-1584556812952-905ffd0c611a?w=600" },
    { prefix: "Savlon Antiseptic Liquid 1000ml", prices: [280, 315], img: "https://images.unsplash.com/photo-1584308666744-24d5c474f2ae?w=600" },
  ],
};

async function seedDatabase() {
  console.log("================================================================");
  console.log("        SCOPE-X FLUTTERZON DATA SEEDER (Task F2)                ");
  console.log("================================================================");
  console.log(`Connecting to MongoDB at: ${MONGODB_URI.replace(/:([^:@]+)@/, ":****@")} ...`);

  await mongoose.connect(MONGODB_URI, {
    maxPoolSize: 10,
    serverSelectionTimeoutMS: 5000,
  });
  console.log("✓ Connected to MongoDB.");

  // Clear existing collections
  console.log("\n[1/5] Cleaning existing collections...");
  await Promise.all([
    User.deleteMany({}),
    Product.deleteMany({}),
    Order.deleteMany({}),
    FourImagesOffer.deleteMany({}),
  ]);
  console.log("✓ Existing collections purged.");

  // 1. Create Core Users & Benchmark Users
  console.log("\n[2/5] Creating admin and customer users...");
  const hashedPassword = await bcrypt.hash("123456", 8);

  const usersToInsert = [
    {
      name: "Customer User",
      email: "user@email.com",
      password: hashedPassword,
      address: "221B Baker Street, Flat 4, London",
      type: "user",
      cart: [],
      saveForLater: [],
      keepShoppingFor: [],
      wishList: [],
    },
    {
      name: "Administrator",
      email: "admin@email.com",
      password: hashedPassword,
      address: "Amazon HQ Campus, Seattle WA",
      type: "admin",
      cart: [],
      saveForLater: [],
      keepShoppingFor: [],
      wishList: [],
    },
  ];

  for (let i = 1; i <= 20; i++) {
    usersToInsert.push({
      name: `Benchmark Buyer ${i}`,
      email: `buyer${i}@email.com`,
      password: hashedPassword,
      address: `${100 + i} Market Street, Tech City, Floor ${i % 5 + 1}`,
      type: "user",
      cart: [],
      saveForLater: [],
      keepShoppingFor: [],
      wishList: [],
    });
  }

  const createdUsers = await User.insertMany(usersToInsert);
  console.log(`✓ Created ${createdUsers.length} users (including user@email.com and admin@email.com).`);

  const customerUser = createdUsers[0];
  const userIds = createdUsers.map((u) => u._id.toString());

  // 2. Generate 540 Products (60 products x 9 categories)
  console.log("\n[3/5] Generating 540 realistic products across 9 categories...");
  const productsToInsert = [];

  for (const category of CATEGORIES) {
    const templates = CATEGORY_CATALOG[category];
    for (let i = 1; i <= 60; i++) {
      const template = templates[(i - 1) % templates.length];
      const variantNumber = Math.floor((i - 1) / templates.length) + 1;
      const basePrice = template.prices[(i - 1) % template.prices.length];
      const price = basePrice + (variantNumber - 1) * 250;

      // Generate ratings from users
      const ratingsCount = (i % 8) + 2; // 2 to 9 ratings
      const ratings = [];
      for (let r = 0; r < ratingsCount; r++) {
        ratings.push({
          userId: userIds[r % userIds.length],
          rating: ((r + i) % 5) + 1, // 1 to 5 stars
        });
      }

      productsToInsert.push({
        name: `${template.prefix} (Edition ${variantNumber}, Series ${String.fromCharCode(65 + (i % 6))})`,
        description: `Authentic ${category} item: high-performance, quality inspected with official manufacturer warranty. Includes standard accessories, fast dispatch packaging, and customer satisfaction guarantee.`,
        images: [
          template.img,
          "https://images.unsplash.com/photo-1526170375885-4d8ecf77b99f?w=600",
        ],
        quantity: 20 + ((i * 7) % 250), // stock between 20 and 270
        price,
        category,
        ratings,
      });
    }
  }

  const createdProducts = await Product.insertMany(productsToInsert);
  console.log(`✓ Inserted ${createdProducts.length} products into the catalog.`);

  // 3. Populate Carts, Wishlists, and KeepShoppingFor
  console.log("\n[4/5] Populating user carts, wishlists, and orders...");
  for (let uIdx = 0; uIdx < createdUsers.length; uIdx++) {
    const user = createdUsers[uIdx];
    const cartProducts = [
      { product: createdProducts[(uIdx * 3) % createdProducts.length], quantity: 1 },
      { product: createdProducts[(uIdx * 3 + 1) % createdProducts.length], quantity: 2 },
    ];
    const wishListProducts = [
      { product: createdProducts[(uIdx * 5 + 2) % createdProducts.length] },
    ];
    const keepShopping = [
      { product: createdProducts[(uIdx * 7) % createdProducts.length] },
      { product: createdProducts[(uIdx * 7 + 3) % createdProducts.length] },
    ];

    await User.findByIdAndUpdate(user._id, {
      cart: cartProducts,
      wishList: wishListProducts,
      keepShoppingFor: keepShopping,
    });
  }

  // 4. Create 25 Realistic Orders
  const ordersToInsert = [];
  const orderStatuses = [0, 1, 2, 3, 4]; // Received, Dispatched, In Transit, Delivered
  const now = Date.now();

  for (let o = 1; o <= 25; o++) {
    const buyer = createdUsers[o % createdUsers.length];
    const p1 = createdProducts[(o * 4) % createdProducts.length];
    const p2 = createdProducts[(o * 4 + 1) % createdProducts.length];
    const q1 = (o % 3) + 1;
    const q2 = 1;
    const total = p1.price * q1 + p2.price * q2;
    const orderedAt = now - (25 - o) * 86400000; // spread over past 25 days

    ordersToInsert.push({
      products: [
        { product: p1, quantity: q1 },
        { product: p2, quantity: q2 },
      ],
      totalPrice: total,
      address: buyer.address || "101 Main Street, Apartment 4B",
      userId: buyer._id.toString(),
      orderedAt,
      status: orderStatuses[o % orderStatuses.length],
    });
  }

  const createdOrders = await Order.insertMany(ordersToInsert);
  console.log(`✓ Created ${createdOrders.length} realistic historical orders.`);

  // 5. Create 4-Images Promotional Offers for Home Screen
  console.log("\n[5/5] Creating 4-images promotional offer cards...");
  const offers = [
    {
      title: "Latest Flagship Smartphones | Up to 40% Off",
      category: "Mobiles",
      images: [
        "https://images.unsplash.com/photo-1695048133142-1a20484d2569?w=300",
        "https://images.unsplash.com/photo-1610945415295-d9bbf067e59c?w=300",
        "https://images.unsplash.com/photo-1598327105666-5b89351aff97?w=300",
        "https://images.unsplash.com/photo-1511707171634-5f897ff02aa9?w=300",
      ],
      labels: ["iPhone 15", "Galaxy S24", "OnePlus 12", "Pixel 8 Pro"],
    },
    {
      title: "Upgrade Your Workspace | Laptops & Audio",
      category: "Electronics",
      images: [
        "https://images.unsplash.com/photo-1517336714731-489689fd1ca8?w=300",
        "https://images.unsplash.com/photo-1505740420928-5e560c06d30e?w=300",
        "https://images.unsplash.com/photo-1544244015-0df4b3ffc6b0?w=300",
        "https://images.unsplash.com/photo-1593642632823-8f785ba67e45?w=300",
      ],
      labels: ["MacBook", "Sony XM5", "iPad Air", "Dell XPS"],
    },
    {
      title: "Trendy Fashion Picks | Min 50% Off",
      category: "Fashion",
      images: [
        "https://images.unsplash.com/photo-1542272604-780c96856592?w=300",
        "https://images.unsplash.com/photo-1542291026-7eec264c27ff?w=300",
        "https://images.unsplash.com/photo-1556905055-8f358a7a47b2?w=300",
        "https://images.unsplash.com/photo-1524805444758-089113d48a6d?w=300",
      ],
      labels: ["Denim", "Sneakers", "Hoodies", "Watches"],
    },
    {
      title: "Home & Kitchen Essentials | Best Sellers",
      category: "Home",
      images: [
        "https://images.unsplash.com/photo-1558317374-067fb5f30001?w=300",
        "https://images.unsplash.com/photo-1550524514-9636edd119a8?w=300",
        "https://images.unsplash.com/photo-1602143407151-7111542de6e8?w=300",
        "https://images.unsplash.com/photo-1574269909862-7e1d70bb8078?w=300",
      ],
      labels: ["Vacuums", "Smart Bulbs", "Flasks", "Mixers"],
    },
  ];

  await FourImagesOffer.insertMany(offers);
  console.log(`✓ Inserted ${offers.length} 4-image home screen promotional cards.`);

  console.log("\n================================================================");
  console.log("            SEEDING COMPLETED SUCCESSFULLY!                     ");
  console.log("================================================================");
  console.log(`Users:        ${createdUsers.length} accounts`);
  console.log(`Products:     ${createdProducts.length} items (across 9 categories)`);
  console.log(`Orders:       ${createdOrders.length} records`);
  console.log(`Promotions:   ${offers.length} cards`);
  console.log("Default Login:");
  console.log("  Customer: user@email.com  / 123456");
  console.log("  Admin:    admin@email.com / 123456");
  console.log("================================================================\n");

  await mongoose.disconnect();
  process.exit(0);
}

seedDatabase().catch((err) => {
  console.error("FATAL: Seeding failed:", err);
  process.exit(1);
});
