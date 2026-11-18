# Flutterzon Architecture Map & SCOPE-X Instrumentation Specification

> **Document Status**: Complete (Task F1 Inspection)  
> **Target System**: Flutterzon (Amazon Clone) — Mobile/Web Client & Node.js Backend  
> **Source Directory**: `amazon-clone/flutterzon_bloc` (Client + Server) & `amazon-clone/flutterzon-web` (React Web)

---

## 1. System Structure & Client Architecture

### 1.1 Folder Hierarchy
```
amazon-clone/
├── flutterzon_bloc/              # Flutter Mobile & Web Client + Node.js Backend
│   ├── lib/                      # Flutter client application source code
│   │   ├── main.dart             # Flutter entrypoint (HydratedBloc, dotenv loader, routing)
│   │   └── src/
│   │       ├── config/           # App themes and GoRouter navigation definitions
│   │       ├── data/             # API data sources, models, and repository implementations
│   │       ├── logic/            # BLoC / Cubit state management classes
│   │       ├── presentation/     # UI screens, widgets, and navigation bars
│   │       └── utils/            # Constants, string tables, formatters, and auth utilities
│   ├── server/                   # Node.js + Express + Mongoose REST Backend
│   │   ├── index.js              # Server entrypoint and route mounting
│   │   ├── middlewares/          # Auth and Admin JWT token validation middleware
│   │   ├── model/                # Mongoose database schemas and models
│   │   ├── routes/               # Express route handlers
│   │   └── package.json          # Node dependencies and scripts
│   ├── assets/                   # Static assets, fonts (Amazon Ember), and payment manifests
│   ├── web/                      # Flutter Web shell (index.html, manifest.json)
│   └── pubspec.yaml              # Flutter dependencies and asset definitions
└── flutterzon-web/               # Standalone React 18 + Vite Web Client
```

### 1.2 Client Frameworks, Versions & Language
- **Language**: Dart `>=3.1.5 <4.0.0`
- **Client Framework**: Flutter (compatible with Flutter 3.16+)
- **State Management**:
  - `bloc: ^8.1.2` & `flutter_bloc: ^8.1.3` (BLoC pattern & Cubits across Auth, Cart, Admin, Orders)
  - `hydrated_bloc: ^9.1.2` (Persistent bloc states saved to device documents directory)
- **Routing**: `go_router: ^12.1.1`
- **Local Persistence**: `shared_preferences: ^2.2.2`

### 1.3 Client-to-Backend Networking
- **HTTP Client**: Uses standard `package:http/http.dart` (`http.Client()`), **not** Dio.
- **Base-URL Configuration File**:
  - Defined in `lib/src/utils/constants/strings.dart`:
    ```dart
    import 'package:flutter_dotenv/flutter_dotenv.dart';
    final secureUri = dotenv.env['URI'];
    String uri = secureUri!;
    ```
  - Loaded in `lib/main.dart` via `await dotenv.load(fileName: "config.env");`.
- **Auth Header & Token Handling**:
  - Header Name: `'x-auth-token'`
  - On sign-in (`auth_bloc.dart`), the JWT received from `POST /api/signin` is saved to `SharedPreferences`:
    ```dart
    await prefs.setString('x-auth-token', user.token);
    ```
  - Retrieved via `getToken()` in `lib/src/utils/utils.dart`:
    ```dart
    Future<String> getToken() async {
      SharedPreferences pref = await SharedPreferences.getInstance();
      return pref.getString('x-auth-token')!;
    }
    ```
  - Sent on all protected endpoints in the request headers:
    `{'Content-Type': 'application/json; charset=UTF-8', 'x-auth-token': token}`.

---

## 2. Backend Architecture & Route Inventory

### 2.1 Backend Framework & Entrypoint
- **Framework**: Express.js `^4.18.2` on Node.js
- **Entry File**: `amazon-clone/flutterzon_bloc/server/index.js`
- **Port**: Configured via `process.env.PORT` (defaults to port when set, e.g., `8000` or `5000`).

### 2.2 Middleware in Use
1. `express.json()`: Built-in body parser for JSON payloads.
2. `middlewares/auth.js`:
   - Inspects `req.header('x-auth-token')`.
   - Validates token with `jwt.verify(token, "passwordKey")`.
   - Populates `req.user = isverified.id` and `req.token = token`.
3. `middlewares/admin.js`:
   - Inspects `req.header('x-auth-token')` and verifies JWT.
   - Queries `User.findById(isVerified.id)`. Rejects if `user.type == "user"` or `"seller"`.

### 2.3 Route Inventory Grouped by Feature

| Feature | HTTP Method | Endpoint | Auth Level | Handler Description |
| :--- | :--- | :--- | :--- | :--- |
| **System** | `GET` | `/flutterzon` | Public | Welcome banner health test |
| **Auth** | `POST` | `/api/signup` | Public | Registers user; hashes password via bcrypt (salt 8) |
| **Auth** | `POST` | `/api/signin` | Public | Validates credentials; returns JWT signed with `passwordKey` |
| **Auth** | `GET` | `/IsTokenValid` | Public | Verifies whether provided `x-auth-token` is active |
| **Auth** | `GET` | `/` | User Auth | Returns currently authenticated user document + token |
| **Products** | `GET` | `/api/products` | User Auth | Filters products by category query parameter (`?category=`) |
| **Products** | `GET` | `/api/products/search/:name` | User Auth | Case-insensitive regex search on product name (`$regex`, `$options: 'i'`) |
| **Products** | `GET` | `/api/deal-of-the-day` | User Auth | Sorts products descending by total rating count and returns top 1 |
| **Ratings** | `POST` | `/api/rate-product` | User Auth | Adds/replaces user rating (1-5) inside product sub-document |
| **Ratings** | `GET` | `/api/get-product-rating/:id` | User Auth | Retrieves requesting user's individual rating for product |
| **Ratings** | `GET` | `/api/get-ratings-average/:id`| User Auth | Computes arithmetic mean of ratings array |
| **Ratings** | `GET` | `/api/get-average-ratings-length/:id` | User Auth | Returns count of ratings for product |
| **Cart** | `GET` | `/api/get-cart` | User Auth | Returns embedded `user.cart` array |
| **Cart** | `POST` | `/api/add-to-cart` | User Auth | Pushes product or increments quantity in `user.cart` |
| **Cart** | `DELETE` | `/api/remove-from-cart/:id` | User Auth | Decrements quantity or splices item when quantity reaches 1 |
| **Cart** | `DELETE` | `/api/delete-from-cart/:id` | User Auth | Unconditionally removes product from `user.cart` |
| **Cart** | `POST` | `/api/save-for-later` | User Auth | Moves product from `user.cart` to `user.saveForLater` |
| **Cart** | `GET` | `/api/get-save-for-later` | User Auth | Fetches items in `user.saveForLater` |
| **Cart** | `DELETE` | `/api/delete-from-later/:id` | User Auth | Deletes product from `user.saveForLater` |
| **Cart** | `POST` | `/api/move-to-cart` | User Auth | Moves product from `user.saveForLater` back to `user.cart` |
| **Wishlist** | `GET` | `/api/get-wish-list` | User Auth | Fetches `user.wishList` |
| **Wishlist** | `POST` | `/api/add-to-wish-list` | User Auth | Adds product to `user.wishList` |
| **Wishlist** | `DELETE` | `/api/delete-from-wish-list/:id` | User Auth | Removes product from `user.wishList` |
| **Wishlist** | `GET` | `/api/is-wishlisted/:id` | User Auth | Returns boolean whether item is wishlisted |
| **Wishlist** | `POST` | `/api/add-to-cart-from-wish-list` | User Auth | Moves item from wishlist to cart |
| **Discovery**| `GET` | `/api/get-keep-shopping-for` | User Auth | Fetches historical browsing list in `user.keepShoppingFor` |
| **Discovery**| `GET` | `/api/add-keep-shopping-for/:id` | User Auth | Appends visited product to `user.keepShoppingFor` |
| **Address** | `POST` | `/api/save-user-address` | User Auth | Updates `user.address` field |
| **Orders** | `POST` | `/api/order` | User Auth | Validates stock, decrements inventory, empties cart, creates Order |
| **Orders** | `POST` | `/api/place-order-buy-now` | User Auth | Creates immediate single-product order (bypasses cart) |
| **Orders** | `GET` | `/api/orders/me` | User Auth | Queries `Order.find({ userId: req.user })` |
| **Orders** | `GET` | `/api/orders/search/:name` | User Auth | Queries orders matching product name regex |
| **Offers** | `GET` | `/api/get-four-images-offer` | User Auth | Returns promotional 4-image grid cards |
| **Admin** | `POST` | `/admin/add-product` | Admin Auth | Creates product document with name, description, price, images |
| **Admin** | `GET` | `/admin/get-products` | Admin Auth | Fetches all products in system |
| **Admin** | `GET` | `/admin/get-category-product/:category` | Admin Auth | Fetches products matching given category |
| **Admin** | `POST` | `/admin/delete-product` | Admin Auth | Deletes product document by ID |
| **Admin** | `GET` | `/admin/get-orders` | Admin Auth | Fetches all system orders |
| **Admin** | `POST` | `/admin/change-order-status` | Admin Auth | Updates order delivery stage (`0: Received` to `4: Delivered`) |
| **Admin** | `GET` | `/admin/analytics` | Admin Auth | Computes category-wise revenue aggregation |
| **Admin** | `POST` | `/admin/add-four-images-offer` | Admin Auth | Creates new 4-image grid promotion |
| **Admin** | `GET` | `/admin/delete-four-images-offer/:offerId` | Admin Auth | Deletes promotional card |

### 2.4 The Critical User Journey
The core e-commerce transaction path traverses the following sequence:
```
1. Sign In:        POST /api/signin            -> Returns JWT token & User record
2. Browse:         GET  /api/deal-of-the-day   -> Top-rated spotlight item
                   GET  /api/products?category -> Category feed items
3. Search:         GET  /api/products/search/:q-> Regex query on Product catalog
4. Product Detail: GET  /api/get-ratings-avg/:id-> Review metrics & specifications
5. Cart:           POST /api/add-to-cart       -> Updates embedded user.cart array
                   GET  /api/get-cart          -> Validates quantity & subtotals
6. Address:        POST /api/save-user-address -> Persists destination delivery address
7. Pay:            Client-side Apple/Google Pay (pay: ^1.1.2) or Simulated Gateway
8. Order:          POST /api/order             -> Decrements inventory, flushes cart, creates Order
```

---

## 3. Data Layer

### 3.1 Database Type & Driver
- **Database**: MongoDB
- **Driver / ODM**: Mongoose `^8.0.0`
- **Connection Creation**: Initialized in `server/index.js`:
  ```javascript
  const userName = process.env.DB_USERNAME;
  const password = encodeURIComponent(process.env.DB_PASSWORD);
  const DB = `mongodb+srv://${userName}:${password}@cluster0.fkliyeh.mongodb.net/flutterzon?retryWrites=true&w=majority`;
  mongoose.connect(DB).then(...);
  ```

### 3.2 Current Pool Settings
- **Connection Pool**: No explicit pool settings configured in `mongoose.connect()`.
- Uses Mongoose 8 driver defaults:
  - `maxPoolSize`: 100
  - `minPoolSize`: 0
  - `connectTimeoutMS`: 30000

### 3.3 Collections & Schema Models
1. **`User`** (`server/model/user.js`):
   - Fields: `name`, `email` (regex validated), `password` (hashed), `address`, `type` (`'user'` or `'admin'`).
   - Embedded Sub-documents: `cart` (`[{ product, quantity }]`), `saveForLater`, `keepShoppingFor`, `wishList`.
2. **`Product`** (`server/model/product.js`):
   - Fields: `name`, `description`, `images` (`[String]`), `quantity` (stock), `price`, `category`.
   - Embedded Sub-documents: `ratings` (`[ratingSchema]`).
3. **`Order`** (`server/model/order.js`):
   - Fields: `products` (`[{ product, quantity }]`), `totalPrice`, `address`, `userId`, `orderedAt` (epoch timestamp), `status` (integer 0-4).
4. **`Rating`** (`server/model/rating.js`):
   - Fields: `userId`, `rating` (Number). Embedded inside `Product`.
5. **`FourImagesOffer`** (`server/model/four_images_offer.js`):
   - Fields: `title`, `images` (`[String]`), `labels` (`[String]`), `category`.

### 3.4 Indexes
- No explicit compound or text search indexes defined. Only default `_id` index.
- Search query `/api/products/search/:name` performs an unindexed full collection regex scan.

### 3.5 Caching & Queues
- **Cache**: **None**. There is no Redis, Memcached, or in-memory LRU cache. Every read touches MongoDB.
- **Queues**: **None**. There is no RabbitMQ, Kafka, or Bull queue. Order creation and inventory updates are synchronous operations executed directly inside HTTP request handlers.

---

## 4. External Services

| Service | Client vs. Server | Implementation Details | SCOPE-X Treatment |
| :--- | :--- | :--- | :--- |
| **Payments** | Client (`pay: ^1.1.2`) | Google Pay (`assets/gpay.json`) & Apple Pay (`assets/applepay.json`). The backend does not integrate Stripe/Razorpay; orders are recorded directly upon client callback. | **Simulated / Stubbed**: Livelab can inject artificial payment latency and gateway failure rates (e.g., 2% declined) via SCOPE-X hooks. |
| **Image Storage** | Client (`cloudinary_public: ^0.21.0`) | Client uploads image files directly to Cloudinary and passes CDN URLs to `/admin/add-product`. Backend only stores URL strings. | **Simulated / Mocked**: Use placeholder CDN images or local static mock server to prevent external network egress. |
| **Auth Providers** | Server (Native) | Native JWT tokens with bcrypt password hashing. No OAuth (Google/Apple Sign-In) is invoked. | **Fully Local**: Runs entirely on local Node.js instance. |
| **Push Notifications** | None | Not implemented. | N/A |

---

## 5. Operations, Secrets, Logging & Configuration

1. **Logging**:
   - Only basic `console.log()` statements on server launch and MongoDB connection.
   - No structured logging (Pino/Winston) or request-level access log middleware (Morgan).
2. **Health Endpoints**:
   - `GET /flutterzon` returns plain text `"Welcome to Flutterzon!"`.
   - No standardized JSON `/health`, `/ready`, or Prometheus `/metrics` endpoints.
3. **Environment & Secrets Handling**:
   - Reads `config.env` located in the parent directory (`../config.env`).
   - Keys expected: `PORT`, `DB_USERNAME`, `DB_PASSWORD`.
   - **Hardcoded Secret**: JWT signing key is hardcoded as string `"passwordKey"` in `server/routes/auth.js` and both middlewares.
4. **CORS**:
   - **No CORS middleware enabled in `server/index.js`**.
   - Any browser client running on a different port (e.g. Flutter Web on 5173/8080) will be blocked by browser CORS policy without a proxy or CORS header injection.
5. **Docker**:
   - No existing Dockerfile or docker-compose manifests exist within the Flutterzon directories.

---

## 6. Local Execution & Port Topology

### 6.1 Port Allocation
- **Backend Node.js API**: Default port `process.env.PORT` (Standard: `8000` or `5000`).
- **Local MongoDB**: `27017` (via Homebrew `mongod` or Docker).
- **Flutter Web Client**: Port `5173` or `8080`.
- **Flutterzon React Web**: Port `5173` (Vite dev server).

### 6.2 Emulator & Host Networking
- **iOS Simulator**: Communicates with host at `http://127.0.0.1:<PORT>` or `http://localhost:<PORT>`.
- **Android Emulator**: Cannot reach host via `localhost`. Must target special alias IP:
  - `http://10.0.2.2:<PORT>` (standard Android Studio emulator host loopback).
- **Physical Device**: Requires the host computer's local Wi-Fi IP (e.g. `http://192.168.1.X:<PORT>`).

### 6.3 Local Run Commands
```bash
# 1. Start Local Database (MongoDB)
mongod --dbpath /opt/homebrew/var/mongodb --logpath /opt/homebrew/var/log/mongodb/mongo.log --fork
# Or via Homebrew service:
brew services start mongodb/brew/mongodb-community

# 2. Start Backend API
cd amazon-clone/flutterzon_bloc/server
export PORT=8000
export DB_USERNAME=localUser
export DB_PASSWORD=localPass
node index.js

# 3. Start Web Client (React Version)
cd amazon-clone/flutterzon-web
npm install
npm run dev -- --port 5173

# 4. Start Flutter Client (Web or Emulator)
cd amazon-clone/flutterzon_bloc
# Set URI in config.env to http://127.0.0.1:8000 (or http://10.0.2.2:8000 for Android)
flutter run -d chrome      # Web
flutter run -d android     # Android Emulator
```

---

## 7. SCOPE-X Insertion Points (Thin, Non-Invasive Hooks)

To comply with the rule to keep all SCOPE-X code outside `amazon/` and `flutterzon_bloc/`, we design non-invasive wrappers in `livelab/`:

```
┌────────────────────────────────────────────────────────┐
│                      Client App                        │
│             (Flutterzon Web or Mobile)                 │
└───────────────────────────┬────────────────────────────┘
                            │
                            ▼
┌────────────────────────────────────────────────────────┐
│           SCOPE-X Livelab Proxy / Sidecar              │
│                     (Port 8000)                        │
│  - Captures RPS, latency percentiles, error rate       │
│  - Parameter Knobs: artificial delay & error injection │
│  - Concurrency throttle & connection limiter           │
└───────────────────────────┬────────────────────────────┘
                            │
                            ▼
┌────────────────────────────────────────────────────────┐
│             Flutterzon Backend Service                 │
│              (Ports 8105+; was 8005)                   │
│  - Express.js route handlers                           │
│  - Mongoose models & queries                           │
└───────────────────────────┬────────────────────────────┘
                            │
                            ▼
┌────────────────────────────────────────────────────────┐
│                   MongoDB Database                     │
└────────────────────────────────────────────────────────┘
```

1. **Request Middleware / Reverse Proxy (`livelab/proxy.py` or Node wrapper)**:
   - Placed directly in front of `server/index.js` or mounted as an external Express middleware.
   - Measures in-flight concurrency, RPS, response latency (p50, p95, p99), HTTP status codes.
   - Enforces CORS headers so Flutter Web and React Web can connect smoothly.
2. **Database-Call Wrapper**:
   - Non-invasive Mongoose plugin or connection URI override (`MONGODB_URI`).
   - Allows SCOPE-X to simulate connection pool bottlenecks (`maxPoolSize: 2` to `50`) and query stalls without modifying collection schemas.
3. **Fault & Latency Injection Hooks**:
   - Programmable delay pipeline in the Livelab proxy: delays request execution by `knob.latency_ms`.
   - Programmable fault injector: randomly fails requests with HTTP 500 / 503 based on `knob.error_rate_pct`.
4. **Config Knobs**:
   - Central state managed in `livelab/state.py` exposing:
     - `latency_ms`: min `0`, max `2000`, default `0`, hard safety max `5000`.
     - `error_rate_pct`: min `0.0`, max `50.0`, default `0.0`, hard safety max `100.0`.
     - `db_pool_size`: min `2`, max `50`, default `10`, hard safety max `100`.
     - `concurrency_limit`: min `5`, max `200`, default `50`, hard safety max `500`.
     - Auto-revert timer (default 30 seconds).
     - Global "Reset to Baseline" command.

---

## 8. Risks of Latency & Fault Injection

1. **Unbounded Client Wait Times**:
   - `http.Client()` calls in Dart do not define `.timeout()`. If backend latency is set to `>10s`, client screens will spin indefinitely without failing gracefully.
2. **Unhandled Null Assertion Crashes**:
   - `getToken()` in `utils.dart` uses `pref.getString('x-auth-token')!`. If a 401 response clears the token in one view while another concurrent Cubit tries to fetch data, an unhandled Dart runtime exception will crash that widget subtree.
3. **Database Consistency Hazards**:
   - `POST /api/order` iterates over products, updates stock, and saves documents individually without a multi-document ACID transaction session.
   - Injecting latency during checkout order processing creates a wide concurrency window for race conditions, causing inventory undercounts or inconsistent cart states.
4. **Permanent JWT Tokens**:
   - Tokens never expire on the server (no `expiresIn` set during `jwt.sign`). Simulating token refresh or auth expiration requires client-side cache clearance.

---

## 9. Recommended SCOPE-X Instrumentation Plan

- **Step 1 (Task F2)**: Build `livelab/proxy.py` (or Node-based sidecar) listening on port `8000` forwarding to Flutterzon server on internal port `8105` (moved from 8005 on 2026-11-18 to avoid the Constraint Lab's Python services on 8001–8006).
  - Captures real-time metrics (throughput, latency, error rate) into an in-memory ring buffer.
  - Injects CORS headers for seamless web client operation.
- **Step 2 (Task F3)**: Implement controllable parameters (toggles & sliders):
  - Injected latency slider, error rate toggle, throughput rate-limiter, and DB connection ceiling.
  - Enforce auto-revert timer and timestamped event logging.
- **Step 3 (Task F4)**: Build the real-time live monitoring dashboard panel in `livelab/` connected via WebSockets/SSE to visualize live telemetry reacting to knob changes.

