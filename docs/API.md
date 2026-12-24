# API of Inventory demand planner

Create a key on the account page and send it as `Authorization: Bearer <key>`. Errors have a `code` and a `message` that can be shown to people. A running service describes every field at `/docs`.

| Status | Meaning |
|---|---|
| 202 | Accepted; the result follows in the background |
| 401, 403 | Not signed in, or not allowed |
| 402 | A limit of the plan is reached |
| 404 | Not found, also for things of other customers |
| 409 | Somebody else changed it first |
| 422 | The input cannot be used; the message says why |
| 429 | Too many requests; `Retry-After` says how long to wait |

## Inventory demand planner

| Route | What it does |
|---|---|
| `GET /api/v1/inventory-demand-planner/shop` | What is loaded, and whether files are being read or plans calculated. |
| `POST /api/v1/inventory-demand-planner/imports` | UTF-8 CSV files, up to 5 MB together. Without `replace`, rows are added, and rows that exist are corrected; optional columns that are missing or empty keep their value. A day without a sales row counts as no sales. Items: sku, name, supplier, unit_cost, price, on_hand (on_order, pack_size, min_order_qty). Suppliers: supplier, lead_days (lead_days_sd, min_order_value). Sales: date, sku, units (in_stock 1 or 0). The files are read in the background: read the shop until `importing` and `planning` are false. |
| `POST /api/v1/inventory-demand-planner/imports/sample` | Replace everything with an invented shop, to try the product with. |
| `GET /api/v1/inventory-demand-planner/summary` | The figures of the Today page: stock, suggested orders, urgent products and the forecast test. |
| `GET /api/v1/inventory-demand-planner/problems` | Products that need a decision, the most urgent and expensive first. |
| `GET /api/v1/inventory-demand-planner/items` | Products with their plans. `search` looks in names, codes and suppliers. |
| `GET /api/v1/inventory-demand-planner/items/{item_id}` | One product with its weekly history, forecast, test results and open problems. |
| `PATCH /api/v1/inventory-demand-planner/items/{item_id}` | Correct the stock count, or adjust the forecast for something the sales history cannot know. |
| `GET /api/v1/inventory-demand-planner/plan` | One suggested order for each supplier. |
| `POST /api/v1/inventory-demand-planner/plan` | Continue after the calculation stopped with an error. |
| `GET /api/v1/inventory-demand-planner/plan.csv` | The same as a CSV file, one row for each product to order. |
| `GET /api/v1/inventory-demand-planner/orders` | Recorded orders, the newest first. |
| `POST /api/v1/inventory-demand-planner/orders` | Record an order that you placed. Its units count as on order. Nothing is sent to the supplier. |
| `POST /api/v1/inventory-demand-planner/orders/{order_id}/receive` | The whole order arrived: its units move from on order to on hand. |
| `POST /api/v1/inventory-demand-planner/orders/{order_id}/cancel` | The order will not arrive: its units no longer count as on order. |
| `GET /api/v1/inventory-demand-planner/settings` | The planning rules: service level and the days that orders have to cover. |
| `PUT /api/v1/inventory-demand-planner/settings` | Replace the planning rules. All forecasts are calculated again in the background. |
| `GET /api/v1/inventory-demand-planner/suppliers` | Suppliers with delivery times and minimum orders. |
| `PUT /api/v1/inventory-demand-planner/suppliers/{supplier_id}` | Correct a supplier's delivery time or minimum order. Its products are planned again. |
| `POST /api/v1/inventory-demand-planner/notes` | A buying note by Claude, written in the background. Sentences with unsupported numbers are removed. |
| `GET /api/v1/inventory-demand-planner/notes` | Buying notes, the newest first. |
| `GET /api/v1/inventory-demand-planner/notes/{note_id}` | One note. Read it until `status` is no longer `working`. |

## Sign in

| Route | What it does |
|---|---|
| `POST /api/v1/auth/register` | Create an account and an organization. Always answers the same, also when the address is known. |
| `POST /api/v1/auth/verify` | Confirm an email address with the token from the message. |
| `POST /api/v1/auth/login` | Sign in and get the session cookie. |
| `POST /api/v1/auth/logout` | End this session. |
| `POST /api/v1/auth/request-reset` | Send a link for a new password, if the account exists. |
| `POST /api/v1/auth/reset` | Choose a new password with the token from the message. Ends every session. |
| `POST /api/v1/auth/accept-invitation` | Join an organization with the token from the invitation. |

## Account

| Route | What it does |
|---|---|
| `GET /api/v1/account/me` | Who is signed in, and for which organization. |
| `GET /api/v1/account/members` | The people in your organization. |
| `POST /api/v1/account/invitations` | Invite somebody by email. Needs the admin role. |
| `DELETE /api/v1/account/members/{user_id}` | Remove somebody from your organization. Needs the admin role. |
| `GET /api/v1/account/api-keys` | Your organization's API keys, without the keys themselves. |
| `POST /api/v1/account/api-keys` | Create a key for your own programs. It is shown only once. |
| `DELETE /api/v1/account/api-keys/{key_id}` | Make a key useless at once. |
| `GET /api/v1/account/ai-usage` | AI cost of your organization this month, and its limit. |
| `GET /api/v1/account/history` | The latest 100 changes to members, keys and plan. |
| `GET /api/v1/products` | The products of this service. |
